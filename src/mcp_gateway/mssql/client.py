from __future__ import annotations

import asyncio
import re
from typing import Any

from .config import MssqlConnectionConfig

_READ_ONLY_PREFIX = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|grant|revoke|deny|create|merge|"
    r"exec|execute|call|bulk|openrowset|opendatasource|openquery|"
    r"backup|restore|dbcc|kill|shutdown|waitfor|reconfigure|into)\b",
    re.IGNORECASE,
)

# sys.schemas에는 고정 DB 역할과 동명의 스키마가 같이 들어있어서 목록에서 걸러낸다.
_SYSTEM_SCHEMAS = (
    "sys",
    "INFORMATION_SCHEMA",
    "guest",
    "db_owner",
    "db_accessadmin",
    "db_securityadmin",
    "db_ddladmin",
    "db_backupoperator",
    "db_datareader",
    "db_datawriter",
    "db_denydatareader",
    "db_denydatawriter",
)
_SYSTEM_SCHEMA_LIST = ", ".join(f"'{s}'" for s in _SYSTEM_SCHEMAS)

# 컬럼 타입을 "nvarchar(50)", "decimal(18,2)"처럼 길이/정밀도까지 붙여 표기한다.
# nchar/nvarchar의 max_length는 바이트 수라서 2로 나눠야 문자 수가 된다.
_DATA_TYPE_EXPR = """
    t.name + CASE
        WHEN t.name IN ('varchar', 'char', 'varbinary', 'binary')
            THEN '(' + IIF(c.max_length = -1, 'max', CAST(c.max_length AS varchar(10))) + ')'
        WHEN t.name IN ('nvarchar', 'nchar')
            THEN '(' + IIF(c.max_length = -1, 'max', CAST(c.max_length / 2 AS varchar(10))) + ')'
        WHEN t.name IN ('decimal', 'numeric')
            THEN '(' + CAST(c.precision AS varchar(10)) + ',' + CAST(c.scale AS varchar(10)) + ')'
        WHEN t.name IN ('datetime2', 'time', 'datetimeoffset')
            THEN '(' + CAST(c.scale AS varchar(10)) + ')'
        ELSE ''
    END
"""


def _validate_read_only_sql(sql: str) -> str:
    """SELECT/WITH 단일 문장인지 검증하고, 끝의 세미콜론을 제거해 반환한다.

    PostgreSQL과 달리 SQL Server에는 읽기 전용 트랜잭션이 없어서
    (asyncpg의 transaction(readonly=True)에 해당하는 것이 없다)
    이 정규식 가드와 계정 권한(db_datareader)이 유일한 방어선이다.
    SELECT ... INTO 는 새 테이블을 만드는 쓰기 구문이므로 into도 함께 막는다.
    """
    stripped = sql.strip()
    body = stripped[:-1].strip() if stripped.endswith(";") else stripped

    if ";" in body:
        raise ValueError(
            "세미콜론으로 구분된 다중 문장은 허용되지 않습니다. SELECT 단일 문장만 실행하세요."
        )
    if not _READ_ONLY_PREFIX.match(body):
        raise ValueError("SELECT 또는 WITH(CTE)로 시작하는 조회 쿼리만 허용됩니다.")
    if _FORBIDDEN_KEYWORDS.search(body):
        raise ValueError("DDL/DML로 해석될 수 있는 키워드가 포함된 쿼리는 허용되지 않습니다.")

    return body


def _quote_ident(name: str) -> str:
    """SQL Server 대괄호 식별자. PostgreSQL의 큰따옴표에 해당한다."""
    return "[" + name.replace("]", "]]") + "]"


class MssqlClient:
    """SQL Server 조회 전용 클라이언트. 연결 1개(=DB 1개)를 담당한다.

    pyodbc는 동기 드라이버라서 모든 쿼리를 asyncio.to_thread로 넘긴다.
    커넥션 1개를 재사용하되, pyodbc 커넥션은 동시 사용에 안전하지 않으므로
    asyncio.Lock으로 직렬화한다.
    """

    def __init__(self, config: MssqlConnectionConfig) -> None:
        self._config = config
        self._conn: Any | None = None
        self._lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return self._config.name

    @property
    def default_schema(self) -> str:
        return self._config.schema

    # ── 커넥션 관리 ──

    def _connect(self) -> Any:
        """pyodbc 커넥션을 생성한다 (스레드에서 호출됨).

        pyodbc는 OS에 ODBC 드라이버가 따로 설치돼 있어야 해서 지연 import 한다.
        없더라도 게이트웨이의 다른 서비스(Jira/GitLab 등)는 그대로 떠야 하기 때문.
        """
        try:
            import pyodbc
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "pyodbc가 설치돼 있지 않습니다. `pip install pyodbc` 후, "
                "OS에 'ODBC Driver 17/18 for SQL Server'도 설치돼 있어야 합니다."
            ) from exc

        return pyodbc.connect(self._config.to_odbc_string(), autocommit=True, timeout=10)

    async def _get_conn(self) -> Any:
        if self._conn is None:
            self._conn = await asyncio.to_thread(self._connect)
        return self._conn

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    # ── 쿼리 실행 헬퍼 ──

    @staticmethod
    def _rows_to_dicts(cursor: Any) -> list[dict[str, Any]]:
        if cursor.description is None:
            return []
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    async def _fetch(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        """SELECT 한 문장을 실행하고 dict 리스트로 돌려준다."""
        conn = await self._get_conn()

        def run() -> list[dict[str, Any]]:
            cursor = conn.cursor()
            try:
                cursor.execute(sql, params)
                return self._rows_to_dicts(cursor)
            finally:
                cursor.close()

        async with self._lock:
            return await asyncio.to_thread(run)

    # ── 스키마 탐색 ──

    async def list_databases(self) -> list[dict[str, Any]]:
        """이 연결과 같은 서버(인스턴스)에 있는 데이터베이스 목록을 조회한다.

        PostgreSQL과 달리 SQL Server는 3-part name(db.schema.table)으로
        같은 인스턴스의 다른 DB를 바로 조회할 수 있어서, 여기 나온 DB를 보려고
        연결을 따로 등록하지 않아도 되는 경우가 많다.
        """
        return await self._fetch(
            """
            SELECT
                d.name AS [database],
                d.state_desc AS state,
                SUSER_SNAME(d.owner_sid) AS owner,
                CAST(HAS_DBACCESS(d.name) AS int) AS connectable
            FROM sys.databases d
            WHERE d.name NOT IN ('master', 'tempdb', 'model', 'msdb')
            ORDER BY d.name
            """
        )

    async def list_schemas(self) -> list[dict[str, Any]]:
        """이 연결이 붙어있는 데이터베이스 안의 스키마 목록을 조회한다."""
        return await self._fetch(
            f"""
            SELECT
                s.name AS [schema],
                USER_NAME(s.principal_id) AS owner,
                CAST(ep.value AS nvarchar(max)) AS comment
            FROM sys.schemas s
            LEFT JOIN sys.extended_properties ep
                ON ep.class = 3 AND ep.major_id = s.schema_id AND ep.name = 'MS_Description'
            WHERE s.name NOT IN ({_SYSTEM_SCHEMA_LIST})
            ORDER BY s.name
            """
        )

    async def list_tables(
        self, schema: str | None = None, name_pattern: str | None = None
    ) -> list[dict[str, Any]]:
        """스키마의 테이블/뷰 목록을 조회한다."""
        conditions = [f"s.name NOT IN ({_SYSTEM_SCHEMA_LIST})"]
        params: list[Any] = []
        if schema:
            conditions.append("s.name = ?")
            params.append(schema)
        if name_pattern:
            conditions.append("o.name LIKE ?")
            params.append(f"%{name_pattern}%")

        sql = f"""
            SELECT
                s.name AS [schema],
                o.name AS table_name,
                CASE o.type
                    WHEN 'U' THEN 'table'
                    WHEN 'V' THEN 'view'
                    ELSE LOWER(LTRIM(RTRIM(o.type)))
                END AS table_type,
                CAST(ep.value AS nvarchar(max)) AS comment
            FROM sys.objects o
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            LEFT JOIN sys.extended_properties ep
                ON ep.class = 1
               AND ep.major_id = o.object_id
               AND ep.minor_id = 0
               AND ep.name = 'MS_Description'
            WHERE o.type IN ('U', 'V')
              AND {" AND ".join(conditions)}
            ORDER BY s.name, o.name
        """
        return await self._fetch(sql, tuple(params))

    async def get_table_schema(self, schema: str, table: str) -> dict[str, Any]:
        """테이블 하나의 컬럼/제약조건/인덱스/코멘트를 조회한다."""
        columns = await self._fetch(
            f"""
            SELECT
                c.name AS column_name,
                {_DATA_TYPE_EXPR} AS data_type,
                CAST(c.is_nullable AS int) AS is_nullable,
                dc.definition AS default_value,
                CAST(ep.value AS nvarchar(max)) AS comment
            FROM sys.columns c
            JOIN sys.objects o ON o.object_id = c.object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            JOIN sys.types t ON t.user_type_id = c.user_type_id
            LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id
            LEFT JOIN sys.extended_properties ep
                ON ep.class = 1
               AND ep.major_id = c.object_id
               AND ep.minor_id = c.column_id
               AND ep.name = 'MS_Description'
            WHERE s.name = ? AND o.name = ?
            ORDER BY c.column_id
            """,
            (schema, table),
        )

        constraints = await self._get_constraints(schema, table)
        indexes = await self._get_indexes(schema, table)

        comment_rows = await self._fetch(
            """
            SELECT CAST(ep.value AS nvarchar(max)) AS comment
            FROM sys.objects o
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            LEFT JOIN sys.extended_properties ep
                ON ep.class = 1
               AND ep.major_id = o.object_id
               AND ep.minor_id = 0
               AND ep.name = 'MS_Description'
            WHERE s.name = ? AND o.name = ?
            """,
            (schema, table),
        )

        return {
            "schema": schema,
            "table": table,
            "comment": comment_rows[0]["comment"] if comment_rows else None,
            "columns": [{**c, "is_nullable": bool(c["is_nullable"])} for c in columns],
            "constraints": constraints,
            "indexes": indexes,
        }

    async def _get_constraints(self, schema: str, table: str) -> list[dict[str, Any]]:
        """PK/UNIQUE/FK/CHECK 제약조건을 {name, type, definition} 형태로 모은다.

        SQL Server에는 pg_get_constraintdef() 같은 함수가 없어서
        컬럼 목록을 따로 읽어와 파이썬에서 정의 문자열을 조립한다.
        """
        key_rows = await self._fetch(
            """
            SELECT
                kc.name AS name,
                kc.type AS type,
                c.name AS column_name
            FROM sys.key_constraints kc
            JOIN sys.objects o ON o.object_id = kc.parent_object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            JOIN sys.index_columns ic
                ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id
            JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
            WHERE s.name = ? AND o.name = ?
            ORDER BY kc.name, ic.key_ordinal
            """,
            (schema, table),
        )

        fk_rows = await self._fetch(
            """
            SELECT
                fk.name AS name,
                pc.name AS column_name,
                rs.name AS ref_schema,
                ro.name AS ref_table,
                rc.name AS ref_column,
                fk.delete_referential_action_desc AS on_delete,
                fk.update_referential_action_desc AS on_update
            FROM sys.foreign_keys fk
            JOIN sys.objects o ON o.object_id = fk.parent_object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id
            JOIN sys.columns pc
                ON pc.object_id = fkc.parent_object_id AND pc.column_id = fkc.parent_column_id
            JOIN sys.objects ro ON ro.object_id = fk.referenced_object_id
            JOIN sys.schemas rs ON rs.schema_id = ro.schema_id
            JOIN sys.columns rc
                ON rc.object_id = fkc.referenced_object_id
               AND rc.column_id = fkc.referenced_column_id
            WHERE s.name = ? AND o.name = ?
            ORDER BY fk.name, fkc.constraint_column_id
            """,
            (schema, table),
        )

        check_rows = await self._fetch(
            """
            SELECT cc.name AS name, cc.definition AS definition
            FROM sys.check_constraints cc
            JOIN sys.objects o ON o.object_id = cc.parent_object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            WHERE s.name = ? AND o.name = ?
            ORDER BY cc.name
            """,
            (schema, table),
        )

        constraints: list[dict[str, Any]] = []

        grouped_keys: dict[str, dict[str, Any]] = {}
        for row in key_rows:
            entry = grouped_keys.setdefault(
                row["name"], {"type": row["type"].strip(), "columns": []}
            )
            entry["columns"].append(row["column_name"])
        for name, entry in grouped_keys.items():
            keyword = "PRIMARY KEY" if entry["type"] == "PK" else "UNIQUE"
            cols = ", ".join(_quote_ident(c) for c in entry["columns"])
            constraints.append(
                {"name": name, "type": entry["type"], "definition": f"{keyword} ({cols})"}
            )

        grouped_fks: dict[str, dict[str, Any]] = {}
        for row in fk_rows:
            entry = grouped_fks.setdefault(
                row["name"],
                {
                    "columns": [],
                    "ref_columns": [],
                    "ref_schema": row["ref_schema"],
                    "ref_table": row["ref_table"],
                    "on_delete": row["on_delete"],
                    "on_update": row["on_update"],
                },
            )
            entry["columns"].append(row["column_name"])
            entry["ref_columns"].append(row["ref_column"])
        for name, entry in grouped_fks.items():
            cols = ", ".join(_quote_ident(c) for c in entry["columns"])
            ref_cols = ", ".join(_quote_ident(c) for c in entry["ref_columns"])
            ref_table = f"{_quote_ident(entry['ref_schema'])}.{_quote_ident(entry['ref_table'])}"
            definition = f"FOREIGN KEY ({cols}) REFERENCES {ref_table} ({ref_cols})"
            if entry["on_delete"] and entry["on_delete"] != "NO_ACTION":
                definition += f" ON DELETE {entry['on_delete'].replace('_', ' ')}"
            if entry["on_update"] and entry["on_update"] != "NO_ACTION":
                definition += f" ON UPDATE {entry['on_update'].replace('_', ' ')}"
            constraints.append({"name": name, "type": "F", "definition": definition})

        for row in check_rows:
            constraints.append(
                {"name": row["name"], "type": "C", "definition": f"CHECK {row['definition']}"}
            )

        return constraints

    async def _get_indexes(self, schema: str, table: str) -> list[dict[str, Any]]:
        """제약조건이 만든 인덱스를 뺀 나머지 인덱스를 CREATE INDEX 문으로 조립한다."""
        rows = await self._fetch(
            """
            SELECT
                i.name AS name,
                i.type_desc AS index_type,
                CAST(i.is_unique AS int) AS is_unique,
                c.name AS column_name,
                CAST(ic.is_included_column AS int) AS is_included,
                CAST(ic.is_descending_key AS int) AS is_descending,
                i.filter_definition AS filter_definition
            FROM sys.indexes i
            JOIN sys.objects o ON o.object_id = i.object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
            JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
            WHERE s.name = ?
              AND o.name = ?
              AND i.is_primary_key = 0
              AND i.is_unique_constraint = 0
              AND i.type > 0
            ORDER BY i.name, ic.is_included_column, ic.key_ordinal
            """,
            (schema, table),
        )

        qualified = f"{_quote_ident(schema)}.{_quote_ident(table)}"
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            entry = grouped.setdefault(
                row["name"],
                {
                    "index_type": row["index_type"],
                    "is_unique": bool(row["is_unique"]),
                    "filter": row["filter_definition"],
                    "key_columns": [],
                    "included_columns": [],
                },
            )
            column = _quote_ident(row["column_name"])
            if row["is_included"]:
                entry["included_columns"].append(column)
            else:
                entry["key_columns"].append(column + (" DESC" if row["is_descending"] else ""))

        indexes: list[dict[str, Any]] = []
        for name, entry in grouped.items():
            unique = "UNIQUE " if entry["is_unique"] else ""
            clustered = "CLUSTERED " if entry["index_type"] == "CLUSTERED" else "NONCLUSTERED "
            key_cols = ", ".join(entry["key_columns"])
            definition = (
                f"CREATE {unique}{clustered}INDEX {_quote_ident(name)} "
                f"ON {qualified} ({key_cols})"
            )
            if entry["included_columns"]:
                definition += f" INCLUDE ({', '.join(entry['included_columns'])})"
            if entry["filter"]:
                definition += f" WHERE {entry['filter']}"
            indexes.append({"name": name, "definition": definition})

        return indexes

    async def search_schema(
        self, keyword: str, schema: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """테이블명/컬럼명/확장 속성(MS_Description) 코멘트에서 키워드를 검색한다."""
        conditions = [f"s.name NOT IN ({_SYSTEM_SCHEMA_LIST})"]
        params: list[Any] = [limit]
        if schema:
            conditions.append("s.name = ?")
            params.append(schema)

        pattern = f"%{keyword}%"
        params.extend([pattern, pattern, pattern, pattern])

        sql = f"""
            SELECT DISTINCT TOP (?)
                s.name AS [schema],
                o.name AS table_name,
                c.name AS column_name,
                CAST(cep.value AS nvarchar(max)) AS column_comment,
                CAST(tep.value AS nvarchar(max)) AS table_comment
            FROM sys.objects o
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            LEFT JOIN sys.columns c ON c.object_id = o.object_id
            LEFT JOIN sys.extended_properties tep
                ON tep.class = 1
               AND tep.major_id = o.object_id
               AND tep.minor_id = 0
               AND tep.name = 'MS_Description'
            LEFT JOIN sys.extended_properties cep
                ON cep.class = 1
               AND cep.major_id = c.object_id
               AND cep.minor_id = c.column_id
               AND cep.name = 'MS_Description'
            WHERE o.type IN ('U', 'V')
              AND {" AND ".join(conditions)}
              AND (
                  o.name LIKE ?
                  OR c.name LIKE ?
                  OR CAST(tep.value AS nvarchar(max)) LIKE ?
                  OR CAST(cep.value AS nvarchar(max)) LIKE ?
              )
            ORDER BY s.name, o.name, c.name
        """
        return await self._fetch(sql, tuple(params))

    async def get_schema_ddl(self, schema: str, name_pattern: str | None = None) -> dict[str, Any]:
        """스키마 내 모든 테이블의 DDL 재료(컬럼/제약/인덱스)를 모은다."""
        tables = await self.list_tables(schema=schema, name_pattern=name_pattern)
        table_names = [t["table_name"] for t in tables if t["table_type"] == "table"]
        table_schemas = []
        for table_name in table_names:
            table_schemas.append(await self.get_table_schema(schema, table_name))
        return {"schema": schema, "table_schemas": table_schemas}

    # ── 임의 조회 실행 ──

    async def execute_query(self, sql: str, limit: int = 200) -> list[dict[str, Any]]:
        """읽기 전용 SELECT 쿼리를 실행한다. INSERT/UPDATE/DELETE/DDL은 거부된다."""
        body = _validate_read_only_sql(sql)
        rows = await self._fetch(body)
        return rows[:limit]

    async def explain_query(self, sql: str, analyze: bool = False) -> str:
        """쿼리 실행 계획을 XML로 조회한다.

        PostgreSQL의 EXPLAIN (FORMAT JSON)과 달리 SQL Server는 XML을 돌려준다.
        analyze=False면 SHOWPLAN_XML(추정 계획, 쿼리를 실제로 실행하지 않음),
        analyze=True면 STATISTICS XML(실제 실행 후 실측치 포함).
        """
        body = _validate_read_only_sql(sql)
        conn = await self._get_conn()
        option = "STATISTICS XML" if analyze else "SHOWPLAN_XML"

        def run() -> str:
            cursor = conn.cursor()
            try:
                cursor.execute(f"SET {option} ON")
                cursor.execute(body)
                # SHOWPLAN_XML은 계획만, STATISTICS XML은 [결과셋 → 계획] 순서로 돌려준다.
                plan_xml = ""
                while True:
                    if cursor.description and len(cursor.description) == 1:
                        rows = cursor.fetchall()
                        if rows and isinstance(rows[0][0], str) and "ShowPlanXML" in rows[0][0]:
                            plan_xml = rows[0][0]
                    if not cursor.nextset():
                        break
                return plan_xml
            finally:
                try:
                    cursor.execute(f"SET {option} OFF")
                finally:
                    cursor.close()

        async with self._lock:
            return await asyncio.to_thread(run)
