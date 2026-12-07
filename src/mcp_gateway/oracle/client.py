from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from .config import OracleConnectionConfig

_READ_ONLY_PREFIX = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|grant|revoke|create|merge|"
    r"execute|exec|call|begin|declare|lock|commit|rollback|savepoint|into|for\s+update)\b",
    re.IGNORECASE,
)

_thick_initialized = False


def _validate_read_only_sql(sql: str) -> str:
    """SELECT/WITH 단일 문장인지 검증하고, 끝의 세미콜론을 제거해 반환한다.

    추가로 실행 전에 SET TRANSACTION READ ONLY 를 걸어 쓰기를 DB 단에서도 막는다.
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


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if hasattr(value, "read"):  # LOB
        return value.read()
    return value


def rows_jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: _to_jsonable(v) for k, v in r.items()} for r in rows]


class OracleClient:
    """Oracle 조회 전용 클라이언트. 연결 1개를 담당한다.

    python-oracledb 동기 API를 asyncio.to_thread로 감싸고, 커넥션 1개를 Lock으로 직렬화한다.
    """

    def __init__(self, config: OracleConnectionConfig) -> None:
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
        global _thick_initialized
        try:
            import oracledb
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("oracledb가 설치돼 있지 않습니다. `pip install oracledb`") from exc

        if self._config.thick_mode and not _thick_initialized:
            oracledb.init_oracle_client(lib_dir=self._config.lib_dir or None)
            _thick_initialized = True

        conn = oracledb.connect(
            user=self._config.user,
            password=self._config.password,
            dsn=self._config.dsn(),
            tcp_connect_timeout=10,
        )
        conn.call_timeout = 60_000
        return conn

    async def _get_conn(self) -> Any:
        if self._conn is None:
            self._conn = await asyncio.to_thread(self._connect)
        return self._conn

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    # ── 쿼리 실행 ──

    async def _fetch(
        self, sql: str, params: dict[str, Any] | None = None, max_rows: int | None = None
    ) -> list[dict[str, Any]]:
        conn = await self._get_conn()

        def run() -> list[dict[str, Any]]:
            cursor = conn.cursor()
            try:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(sql, params or {})
                columns = [d[0] for d in cursor.description or []]
                raw = cursor.fetchmany(max_rows) if max_rows else cursor.fetchall()
                return [dict(zip(columns, row)) for row in raw]
            finally:
                cursor.close()
                conn.rollback()  # 읽기 전용 트랜잭션 종료

        async with self._lock:
            try:
                return await asyncio.to_thread(run)
            except Exception:
                # 끊긴 커넥션이면 다음 호출에서 다시 붙도록 버린다
                broken, self._conn = self._conn, None
                if broken is not None:
                    try:
                        await asyncio.to_thread(broken.close)
                    except Exception:
                        pass
                raise

    # ── 스키마 탐색 ──

    async def list_schemas(self) -> list[dict[str, Any]]:
        """이 계정이 조회할 수 있는 테이블의 소유자(스키마) 목록."""
        return await self._fetch(
            """
            SELECT owner AS schema_name, COUNT(*) AS table_count
            FROM all_tables
            GROUP BY owner
            ORDER BY owner
            """
        )

    async def list_tables(
        self, schema: str | None = None, name_pattern: str | None = None
    ) -> list[dict[str, Any]]:
        conditions = ["1 = 1"]
        params: dict[str, Any] = {}
        if schema:
            conditions.append("o.owner = :owner")
            params["owner"] = schema.upper()
        if name_pattern:
            conditions.append("o.object_name LIKE :pat")
            params["pat"] = f"%{name_pattern.upper()}%"
        return await self._fetch(
            f"""
            SELECT o.owner AS schema_name, o.object_name AS table_name,
                   LOWER(o.object_type) AS table_type, c.comments AS table_comment
            FROM all_objects o
            LEFT JOIN all_tab_comments c ON c.owner = o.owner AND c.table_name = o.object_name
            WHERE o.object_type IN ('TABLE', 'VIEW')
              AND {" AND ".join(conditions)}
            ORDER BY o.owner, o.object_name
            """,
            params,
        )

    async def get_table_schema(self, schema: str, table: str) -> dict[str, Any]:
        params = {"owner": schema.upper(), "tbl": table.upper()}
        columns = await self._fetch(
            """
            SELECT c.column_name,
                   c.data_type ||
                     CASE
                       WHEN c.data_type IN ('VARCHAR2', 'NVARCHAR2', 'CHAR', 'NCHAR', 'RAW')
                         THEN '(' || c.char_length || ')'
                       WHEN c.data_type = 'NUMBER' AND c.data_precision IS NOT NULL
                         THEN '(' || c.data_precision || ',' || c.data_scale || ')'
                       ELSE ''
                     END AS data_type,
                   c.nullable,
                   cc.comments AS column_comment
            FROM all_tab_columns c
            LEFT JOIN all_col_comments cc
              ON cc.owner = c.owner AND cc.table_name = c.table_name AND cc.column_name = c.column_name
            WHERE c.owner = :owner AND c.table_name = :tbl
            ORDER BY c.column_id
            """,
            params,
        )
        constraints = await self._fetch(
            """
            SELECT con.constraint_name, con.constraint_type,
                   LISTAGG(col.column_name, ', ') WITHIN GROUP (ORDER BY col.position) AS columns
            FROM all_constraints con
            JOIN all_cons_columns col
              ON col.owner = con.owner AND col.constraint_name = con.constraint_name
            WHERE con.owner = :owner AND con.table_name = :tbl
              AND con.constraint_type IN ('P', 'U', 'R')
            GROUP BY con.constraint_name, con.constraint_type
            ORDER BY con.constraint_type, con.constraint_name
            """,
            params,
        )
        indexes = await self._fetch(
            """
            SELECT i.index_name, i.uniqueness,
                   LISTAGG(ic.column_name, ', ') WITHIN GROUP (ORDER BY ic.column_position) AS columns
            FROM all_indexes i
            JOIN all_ind_columns ic ON ic.index_owner = i.owner AND ic.index_name = i.index_name
            WHERE i.table_owner = :owner AND i.table_name = :tbl
            GROUP BY i.index_name, i.uniqueness
            ORDER BY i.index_name
            """,
            params,
        )
        comment = await self._fetch(
            "SELECT comments FROM all_tab_comments WHERE owner = :owner AND table_name = :tbl",
            params,
        )
        return {
            "schema": params["owner"],
            "table": params["tbl"],
            "comment": comment[0]["COMMENTS"] if comment else None,
            "columns": columns,
            "constraints": constraints,
            "indexes": indexes,
        }

    async def search_schema(
        self, keyword: str, schema: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """테이블명 · 컬럼명 · 코멘트에서 키워드를 검색한다."""
        params: dict[str, Any] = {"kw": f"%{keyword.upper()}%", "kw_raw": f"%{keyword}%"}
        owner_cond = ""
        if schema:
            owner_cond = "AND c.owner = :owner"
            params["owner"] = schema.upper()
        return await self._fetch(
            f"""
            SELECT c.owner AS schema_name, c.table_name, c.column_name,
                   cc.comments AS column_comment, tc.comments AS table_comment
            FROM all_tab_columns c
            LEFT JOIN all_col_comments cc
              ON cc.owner = c.owner AND cc.table_name = c.table_name AND cc.column_name = c.column_name
            LEFT JOIN all_tab_comments tc ON tc.owner = c.owner AND tc.table_name = c.table_name
            WHERE (c.table_name LIKE :kw OR c.column_name LIKE :kw
                   OR cc.comments LIKE :kw_raw OR tc.comments LIKE :kw_raw)
              {owner_cond}
            ORDER BY c.owner, c.table_name, c.column_id
            """,
            params,
            max_rows=limit,
        )

    # ── 임의 조회 ──

    async def execute_query(self, sql: str, limit: int = 200) -> list[dict[str, Any]]:
        body = _validate_read_only_sql(sql)
        return await self._fetch(body, max_rows=limit)
