from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

_SHOWPLAN_NS = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}"


def _to_jsonable(value: Any) -> Any:
    """pyodbc가 돌려주는 파이썬 값들을 JSON 직렬화 가능한 형태로 변환한다."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


class MssqlRow:
    """pyodbc Row(dict 변환됨)를 JSON 직렬화 가능한 dict로 정리."""

    @staticmethod
    def from_raw(data: dict[str, Any]) -> dict[str, Any]:
        return {k: _to_jsonable(v) for k, v in data.items()}

    @staticmethod
    def from_raw_list(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [MssqlRow.from_raw(r) for r in rows]


def _quote_ident(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _escape_literal(value: str) -> str:
    return value.replace("'", "''")


class MssqlDDL:
    """get_table_schema() 결과를 사람이 읽는 T-SQL DDL 텍스트로 변환."""

    @staticmethod
    def build_table_ddl(table_schema: dict[str, Any]) -> str:
        schema = table_schema["schema"]
        table = table_schema["table"]
        qualified = f"{_quote_ident(schema)}.{_quote_ident(table)}"

        body_lines: list[str] = []
        for col in table_schema["columns"]:
            parts = [f"    {_quote_ident(col['column_name'])} {col['data_type']}"]
            parts.append("NULL" if col["is_nullable"] else "NOT NULL")
            if col.get("default_value"):
                parts.append(f"DEFAULT {col['default_value']}")
            body_lines.append(" ".join(parts))
        for con in table_schema["constraints"]:
            body_lines.append(f"    CONSTRAINT {_quote_ident(con['name'])} {con['definition']}")

        statements = [f"CREATE TABLE {qualified} (\n" + ",\n".join(body_lines) + "\n);"]

        for idx in table_schema["indexes"]:
            statements.append(idx["definition"] + ";")

        # SQL Server에는 COMMENT ON이 없어서 확장 속성(MS_Description)으로 표현한다.
        if table_schema.get("comment"):
            statements.append(
                MssqlDDL._extended_property(schema, table, None, table_schema["comment"])
            )
        for col in table_schema["columns"]:
            if col.get("comment"):
                statements.append(
                    MssqlDDL._extended_property(schema, table, col["column_name"], col["comment"])
                )

        return "\n".join(statements)

    @staticmethod
    def _extended_property(
        schema: str, table: str, column: str | None, comment: str
    ) -> str:
        parts = [
            "@name = N'MS_Description'",
            f"@value = N'{_escape_literal(comment)}'",
            "@level0type = N'SCHEMA'",
            f"@level0name = N'{_escape_literal(schema)}'",
            "@level1type = N'TABLE'",
            f"@level1name = N'{_escape_literal(table)}'",
        ]
        if column:
            parts.append("@level2type = N'COLUMN'")
            parts.append(f"@level2name = N'{_escape_literal(column)}'")
        return "EXEC sp_addextendedproperty " + ", ".join(parts) + ";"

    @staticmethod
    def build_schema_ddl(schema_ddl: dict[str, Any]) -> str:
        ddls = [
            MssqlDDL.build_table_ddl(table_schema)
            for table_schema in schema_ddl["table_schemas"]
        ]
        return "\n\n".join(ddls)


class MssqlPlan:
    """SHOWPLAN_XML / STATISTICS XML 결과를 인덱스 사용 여부 중심으로 요약.

    PostgreSQL은 EXPLAIN이 JSON을 주지만 SQL Server는 XML만 주므로
    RelOp 엘리먼트를 재귀적으로 훑어 PostgresPlan과 같은 모양의 dict 리스트로 만든다.
    """

    # 인덱스를 못 타고 대상을 통째로 읽는 연산자들.
    _FULL_SCAN_OPS = ("Table Scan", "Clustered Index Scan", "Index Scan", "Remote Scan")

    @classmethod
    def summarize(cls, plan_xml: str) -> list[dict[str, Any]]:
        if not plan_xml:
            return []
        try:
            root = ET.fromstring(plan_xml)
        except ET.ParseError:
            return []

        nodes: list[dict[str, Any]] = []

        def walk(element: ET.Element, depth: int) -> None:
            for child in element:
                if child.tag == f"{_SHOWPLAN_NS}RelOp":
                    nodes.append(cls._relop_to_node(child, depth))
                    walk(child, depth + 1)
                else:
                    walk(child, depth)

        walk(root, 0)
        return nodes

    @staticmethod
    def _own_elements(relop: ET.Element) -> list[ET.Element]:
        """이 RelOp에만 속한 하위 엘리먼트들. 중첩된 자식 RelOp 안으로는 들어가지 않는다.

        ElementTree의 .//나 iter()를 쓰면 자식 RelOp의 Object/실측치까지 딸려 올라와
        부모 노드가 자식의 테이블·인덱스를 제 것처럼 보고하게 된다.
        """
        own: list[ET.Element] = []

        def walk(element: ET.Element) -> None:
            for child in element:
                if child.tag == f"{_SHOWPLAN_NS}RelOp":
                    continue
                own.append(child)
                walk(child)

        walk(relop)
        return own

    @classmethod
    def _relop_to_node(cls, relop: ET.Element, depth: int) -> dict[str, Any]:
        entry: dict[str, Any] = {"depth": depth, "node_type": relop.get("PhysicalOp")}
        own = cls._own_elements(relop)

        logical_op = relop.get("LogicalOp")
        if logical_op:
            entry["logical_op"] = logical_op

        estimate_rows = relop.get("EstimateRows")
        if estimate_rows is not None:
            entry["plan_rows"] = float(estimate_rows)
        subtree_cost = relop.get("EstimatedTotalSubtreeCost")
        if subtree_cost is not None:
            entry["total_cost"] = float(subtree_cost)

        # <Object Schema="[dbo]" Table="[Orders]" Index="[IX_Orders_Date]" /> 는
        # 직계 자식이 아니라 연산자 엘리먼트(IndexScan 등) 안에 들어있다.
        for element in own:
            if element.tag == f"{_SHOWPLAN_NS}Object":
                table = element.get("Table")
                index = element.get("Index")
                if table:
                    entry["relation"] = table.strip("[]")
                if index:
                    entry["index"] = index.strip("[]")
                break

        for element in own:
            if element.tag == f"{_SHOWPLAN_NS}ScalarOperator" and element.get("ScalarString"):
                entry["filter"] = element.get("ScalarString")
                break

        # STATISTICS XML(analyze=true)일 때만 실측 행 수가 들어온다.
        # 병렬 실행이면 스레드별로 쪼개져 있어 합산한다.
        actual_rows = 0.0
        has_actual = False
        for element in own:
            if element.tag == f"{_SHOWPLAN_NS}RunTimeCountersPerThread":
                raw = element.get("ActualRows")
                if raw is not None:
                    actual_rows += float(raw)
                    has_actual = True
        if has_actual:
            entry["actual_rows"] = actual_rows

        return entry

    @classmethod
    def warnings(cls, summary: list[dict[str, Any]]) -> list[str]:
        warnings: list[str] = []
        for node in summary:
            node_type = node.get("node_type") or ""
            if node_type in cls._FULL_SCAN_OPS:
                relation = node.get("relation", "?")
                warnings.append(
                    f"{node_type} 발생: 테이블 '{relation}' 전체를 스캔함 — 인덱스를 타지 않음"
                )
            elif node_type in ("Key Lookup", "RID Lookup"):
                relation = node.get("relation", "?")
                warnings.append(
                    f"{node_type} 발생: '{relation}' — 커버링 인덱스가 아니라 본체를 다시 읽음"
                )
        return warnings

    @staticmethod
    def uses_index(summary: list[dict[str, Any]]) -> bool:
        """Seek 연산자가 하나라도 있으면 인덱스를 탄 것으로 본다.

        Clustered Index Scan은 인덱스 '이름'은 붙어 있지만 실제로는 전체 스캔이라
        PostgreSQL처럼 index 키 존재 여부로 판단하면 안 된다.
        """
        return any("Seek" in (node.get("node_type") or "") for node in summary)
