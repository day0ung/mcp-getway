"""Oracle MCP 도구 정의."""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from ..oracle.client import OracleClient, rows_jsonable

logger = logging.getLogger("mcp_gateway.tools.oracle")


def _get_client(ctx: Context, connection: str) -> OracleClient | dict[str, Any]:
    clients: dict[str, OracleClient] = ctx.request_context.lifespan_context["oracle_clients"]
    client = clients.get(connection)
    if client is None:
        return {
            "success": False,
            "error": f"연결 '{connection}'을(를) 찾을 수 없습니다.",
            "available_connections": sorted(clients.keys()),
        }
    return client


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _error(exc: Exception) -> str:
    return _dump({"success": False, "error": f"{type(exc).__name__}: {exc}"})


def register_tools(mcp: FastMCP) -> None:
    """MCP 서버에 Oracle 도구들을 등록한다."""

    @mcp.tool()
    async def oracle_list_connections(ctx: Context) -> str:
        """이 게이트웨이에 설정된 Oracle 연결 이름 목록을 조회한다."""
        clients: dict[str, OracleClient] = ctx.request_context.lifespan_context["oracle_clients"]
        return _dump(
            [
                {"connection": name, "default_schema": client.default_schema}
                for name, client in sorted(clients.items())
            ]
        )

    @mcp.tool()
    async def oracle_list_schemas(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 Oracle 연결 이름")],
    ) -> str:
        """이 계정이 조회할 수 있는 테이블의 소유자(스키마) 목록과 테이블 수를 조회한다."""
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return _dump(client)
        try:
            return _dump(rows_jsonable(await client.list_schemas()))
        except Exception as exc:
            logger.warning("oracle_list_schemas 실패: %s", exc)
            return _error(exc)

    @mcp.tool()
    async def oracle_list_tables(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 Oracle 연결 이름")],
        schema: Annotated[
            str, Field(description="소유자(스키마)명 (비우면 연결 기본 스키마)", default="")
        ] = "",
        name_pattern: Annotated[
            str, Field(description="테이블명 부분 일치 검색어 (선택)", default="")
        ] = "",
    ) -> str:
        """Oracle 테이블/뷰 목록을 코멘트와 함께 조회한다."""
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return _dump(client)
        try:
            rows = await client.list_tables(
                schema=schema or client.default_schema, name_pattern=name_pattern or None
            )
            return _dump(rows_jsonable(rows))
        except Exception as exc:
            logger.warning("oracle_list_tables 실패: %s", exc)
            return _error(exc)

    @mcp.tool()
    async def oracle_get_table_schema(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 Oracle 연결 이름")],
        table: Annotated[str, Field(description="테이블명")],
        schema: Annotated[
            str, Field(description="소유자(스키마)명 (비우면 연결 기본 스키마)", default="")
        ] = "",
    ) -> str:
        """테이블의 컬럼 · 타입 · 코멘트 · 제약조건(PK/UK/FK) · 인덱스를 조회한다."""
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return _dump(client)
        try:
            raw = await client.get_table_schema(schema or client.default_schema, table)
            return _dump(
                {
                    **raw,
                    "columns": rows_jsonable(raw["columns"]),
                    "constraints": rows_jsonable(raw["constraints"]),
                    "indexes": rows_jsonable(raw["indexes"]),
                }
            )
        except Exception as exc:
            logger.warning("oracle_get_table_schema 실패: %s", exc)
            return _error(exc)

    @mcp.tool()
    async def oracle_search_schema(
        ctx: Context,
        connection: Annotated[str, Field(description="조회할 Oracle 연결 이름")],
        keyword: Annotated[str, Field(description="검색 키워드 — 테이블명/컬럼명/코멘트에서 검색")],
        schema: Annotated[str, Field(description="소유자(스키마)명 필터 (선택)", default="")] = "",
        limit: Annotated[int, Field(description="최대 결과 수", default=50)] = 50,
    ) -> str:
        """테이블명 · 컬럼명 · 코멘트에서 키워드로 스키마를 검색한다."""
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return _dump(client)
        try:
            rows = await client.search_schema(keyword, schema=schema or None, limit=limit)
            return _dump(rows_jsonable(rows))
        except Exception as exc:
            logger.warning("oracle_search_schema 실패: %s", exc)
            return _error(exc)

    @mcp.tool()
    async def oracle_execute_query(
        ctx: Context,
        connection: Annotated[str, Field(description="쿼리를 실행할 Oracle 연결 이름")],
        sql: Annotated[str, Field(description="실행할 SELECT 쿼리 (단일 문장, SELECT/WITH만 허용)")],
        limit: Annotated[int, Field(description="최대 반환 행 수", default=200)] = 200,
    ) -> str:
        """읽기 전용 SELECT 쿼리를 실행한다. 쓰기 문장은 거부하고, READ ONLY 트랜잭션으로 실행한다."""
        logger.info("oracle_execute_query 호출: connection=%s, sql=%s", connection, sql[:200])
        client = _get_client(ctx, connection)
        if isinstance(client, dict):
            return _dump(client)
        try:
            return _dump(rows_jsonable(await client.execute_query(sql, limit=limit)))
        except Exception as exc:
            logger.warning("oracle_execute_query 실패: %s", exc)
            return _error(exc)
