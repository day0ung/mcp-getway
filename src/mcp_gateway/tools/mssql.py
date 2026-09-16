"""SQL Server(MSSQL) MCP 도구 정의."""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from ..mssql.client import MssqlClient
from ..mssql.models import MssqlDDL, MssqlPlan, MssqlRow

logger = logging.getLogger("mcp_gateway.tools.mssql")


def _get_client(ctx: Context, connection: str) -> MssqlClient | dict[str, Any]:
    """lifespan에 등록된 연결 중 이름이 일치하는 클라이언트를 찾는다.

    없으면 사용 가능한 연결 목록을 담은 에러 dict를 돌려준다.
    """
    clients: dict[str, MssqlClient] = ctx.request_context.lifespan_context["mssql_clients"]
    client = clients.get(connection)
    if client is None:
        return {
            "success": False,
            "error": f"연결 '{connection}'을(를) 찾을 수 없습니다.",
            "available_connections": sorted(clients.keys()),
        }
    return client


def register_tools(mcp: FastMCP) -> None:
    """MCP 서버에 SQL Server 도구들을 등록한다."""

    @mcp.tool()
    async def mssql_list_connections(ctx: Context) -> str:
        """이 게이트웨이에 설정된 SQL Server 연결(DB) 이름 목록을 조회한다."""
        clients: dict[str, MssqlClient] = ctx.request_context.lifespan_context["mssql_clients"]
        result = [
            {"connection": name, "default_schema": client.default_schema}
            for name, client in sorted(clients.items())
        ]
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_list_databases(
        ctx: Context,
        connection: Annotated[
            str,
            Field(
                description=(
                    "이미 등록된 DB 연결 이름 (예: dev). "
                    "그 연결과 같은 서버(인스턴스)에 있는 전체 데이터베이스 목록을 조회한다"
                )
            ),
        ],
    ) -> str:
        """연결이 속한 SQL Server 인스턴스의 전체 데이터베이스 목록을 조회한다.

        SQL Server는 3-part name(DB.스키마.테이블)으로 같은 인스턴스의 다른 DB를
        바로 조회할 수 있어서, 계정에 권한만 있으면 연결을 따로 등록하지 않아도 된다.
        """
        logger.info("mssql_list_databases 호출: connection=%s", connection)
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        rows = await client.list_databases()
        result = MssqlRow.from_raw_list(rows)
        logger.info("mssql_list_databases 완료: %d건", len(result))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_list_schemas(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 DB 연결 이름")],
    ) -> str:
        """연결된 데이터베이스 안의 스키마 목록을 조회한다."""
        logger.info("mssql_list_schemas 호출: connection=%s", connection)
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        rows = await client.list_schemas()
        result = MssqlRow.from_raw_list(rows)
        logger.info("mssql_list_schemas 완료: %d건", len(result))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_list_tables(
        ctx: Context,
        connection: Annotated[
            str, Field(description="조회할 DB 연결 이름 (mssql_list_connections로 확인)")
        ],
        schema: Annotated[
            str, Field(description="스키마명으로 필터링 (선택, 비우면 전체 스키마)", default="")
        ] = "",
        name_pattern: Annotated[
            str, Field(description="테이블명 부분 일치 검색어 (선택)", default="")
        ] = "",
    ) -> str:
        """SQL Server 테이블/뷰 목록을 조회한다."""
        logger.info(
            "mssql_list_tables 호출: connection=%s, schema=%s, pattern=%s",
            connection,
            schema,
            name_pattern,
        )
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        rows = await client.list_tables(schema=schema or None, name_pattern=name_pattern or None)
        result = MssqlRow.from_raw_list(rows)
        logger.info("mssql_list_tables 완료: %d건", len(result))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_get_table_schema(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 DB 연결 이름")],
        table: Annotated[str, Field(description="테이블명")],
        schema: Annotated[
            str,
            Field(
                description="스키마명 (비우면 연결에 설정된 기본 스키마 사용, 기본값 dbo)",
                default="",
            ),
        ] = "",
    ) -> str:
        """테이블의 컬럼/타입/제약조건/인덱스/코멘트를 조회한다.

        코멘트는 SQL Server 확장 속성(MS_Description)에서 읽는다.
        """
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        schema = schema or client.default_schema
        logger.info("mssql_get_table_schema 호출: %s / %s.%s", connection, schema, table)
        raw = await client.get_table_schema(schema, table)
        result = {
            "schema": raw["schema"],
            "table": raw["table"],
            "comment": raw["comment"],
            "columns": MssqlRow.from_raw_list(raw["columns"]),
            "constraints": MssqlRow.from_raw_list(raw["constraints"]),
            "indexes": MssqlRow.from_raw_list(raw["indexes"]),
        }
        logger.info("mssql_get_table_schema 완료: %s.%s", schema, table)
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_search_schema(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 DB 연결 이름")],
        keyword: Annotated[
            str,
            Field(description='검색 키워드 (예: "주문", "결제") — 테이블명/컬럼명/코멘트에서 검색'),
        ],
        schema: Annotated[str, Field(description="스키마명으로 필터링 (선택)", default="")] = "",
        limit: Annotated[int, Field(description="최대 결과 수", default=50)] = 50,
    ) -> str:
        """테이블명·컬럼명·코멘트에서 키워드로 도메인 스키마를 검색한다."""
        logger.info(
            "mssql_search_schema 호출: connection=%s, keyword=%s, schema=%s",
            connection,
            keyword,
            schema,
        )
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        rows = await client.search_schema(keyword, schema=schema or None, limit=limit)
        result = MssqlRow.from_raw_list(rows)
        logger.info("mssql_search_schema 완료: %d건", len(result))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_get_schema_ddl(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 DB 연결 이름")],
        schema: Annotated[
            str,
            Field(
                description="DDL을 추출할 스키마명 (비우면 연결에 설정된 기본 스키마 사용)",
                default="",
            ),
        ] = "",
        name_pattern: Annotated[
            str, Field(description="테이블명 부분 일치 필터 (선택, 비우면 스키마 전체)", default="")
        ] = "",
    ) -> str:
        """스키마 내 모든 테이블의 CREATE TABLE/INDEX DDL과 확장 속성 코멘트를 생성한다."""
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        schema = schema or client.default_schema
        logger.info(
            "mssql_get_schema_ddl 호출: connection=%s, schema=%s, pattern=%s",
            connection,
            schema,
            name_pattern,
        )
        raw = await client.get_schema_ddl(schema, name_pattern=name_pattern or None)
        ddl = MssqlDDL.build_schema_ddl(raw)
        result = {
            "schema": schema,
            "table_count": len(raw["table_schemas"]),
            "ddl": ddl,
        }
        logger.info("mssql_get_schema_ddl 완료: %d개 테이블", len(raw["table_schemas"]))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_execute_query(
        ctx: Context,
        connection: Annotated[str, Field(description="쿼리를 실행할 DB 연결 이름")],
        sql: Annotated[
            str,
            Field(description="실행할 SELECT 쿼리 (단일 문장, SELECT/WITH만 허용)"),
        ],
        limit: Annotated[int, Field(description="최대 반환 행 수", default=200)] = 200,
    ) -> str:
        """사용자가 입력한 읽기 전용 SELECT 쿼리를 실행하고 결과를 반환한다.

        INSERT/UPDATE/DELETE/DDL, SELECT INTO, EXEC 등 쓰기 성격의 문장은 거부된다.
        """
        logger.info("mssql_execute_query 호출: connection=%s, sql=%s", connection, sql[:200])
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        try:
            rows = await client.execute_query(sql, limit=limit)
        except ValueError as exc:
            logger.warning("mssql_execute_query 거부: %s", exc)
            return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)
        result = MssqlRow.from_raw_list(rows)
        logger.info("mssql_execute_query 완료: %d건", len(result))
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    async def mssql_explain_query(
        ctx: Context,
        connection: Annotated[str, Field(description="분석할 DB 연결 이름")],
        sql: Annotated[str, Field(description="분석할 SELECT 쿼리")],
        analyze: Annotated[
            bool,
            Field(
                description=(
                    "true면 STATISTICS XML로 실제 실행해 실측치까지 포함한다. "
                    "쿼리가 실제로 실행되므로 무거운 쿼리는 주의 "
                    "(기본: false, SHOWPLAN_XML로 추정 계획만 조회)"
                ),
                default=False,
            ),
        ] = False,
    ) -> str:
        """쿼리 실행 계획을 분석해 인덱스 사용 여부·비용·스캔 여부를 확인한다.

        Seek 연산자가 있으면 인덱스를 탄 것으로 보고,
        Table/Index Scan이나 Key Lookup이 있으면 경고로 알려준다.
        """
        logger.info(
            "mssql_explain_query 호출: connection=%s, analyze=%s, sql=%s",
            connection,
            analyze,
            sql[:200],
        )
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return json.dumps(client, ensure_ascii=False)
        try:
            plan_xml = await client.explain_query(sql, analyze=analyze)
        except ValueError as exc:
            logger.warning("mssql_explain_query 거부: %s", exc)
            return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)
        summary = MssqlPlan.summarize(plan_xml)
        result = {
            "analyze": analyze,
            "uses_index": MssqlPlan.uses_index(summary),
            "warnings": MssqlPlan.warnings(summary),
            "plan_summary": summary,
        }
        logger.info("mssql_explain_query 완료: uses_index=%s", result["uses_index"])
        return json.dumps(result, ensure_ascii=False, default=str)
