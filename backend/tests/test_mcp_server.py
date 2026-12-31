import asyncio
import json
import os
import sys
from typing import Any

import psycopg
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent

from overbilling.settings import Settings


def session(supplier_id: str, calls: list[tuple[str, dict[str, Any]]]) -> list[Any]:
    """Runs the server as a subprocess and returns the tool names, then one result per call."""
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "overbilling.mcp_server"],
        env={**os.environ, "MCP_SUPPLIER_ID": supplier_id},
    )

    async def run() -> list[Any]:
        async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            listed = await client.list_tools()
            results: list[Any] = [{tool.name for tool in listed.tools}]
            for name, arguments in calls:
                results.append(await client.call_tool(name, arguments))
            return results

    return asyncio.run(run())


def text(result: CallToolResult) -> str:
    [content] = result.content
    assert isinstance(content, TextContent)
    return content.text


def body(result: CallToolResult) -> Any:
    assert not result.isError, text(result)
    return json.loads(text(result))


def test_a_client_lists_and_calls_the_tools(database_url: str) -> None:
    tools, orders, order, deliveries, history, clauses = session(
        "SUP-12",
        [
            ("find_purchase_orders", {"sku": "NB-BAG-NY", "quantity": "70"}),
            ("get_purchase_order", {"id": "po10066"}),
            ("get_deliveries", {"purchase_order_id": "PO-10066"}),
            ("search_invoice_history", {}),
            ("search_contract", {"query": "NB-BAG-NY laundry bag", "as_of": "2026-01-19"}),
        ],
    )

    assert tools == {
        "find_purchase_orders",
        "get_purchase_order",
        "get_deliveries",
        "search_invoice_history",
        "search_contract",
    }
    assert "PO-10066" in [o["id"] for o in body(orders)["purchase_orders"]]
    assert body(order)["lines"][0]["unit_price"] == "4.30"
    assert all("note_untrusted" in d and "note" not in d for d in body(deliveries)["deliveries"])
    assert len(body(history)["invoices"]) <= 20
    assert {c["contract_id"] for c in body(clauses)["clauses"]} == {"CON-1012"}


def test_another_suppliers_records_cannot_be_read(database_url: str) -> None:
    # PO-10066 and LED-10199 belong to SUP-12 and SUP-08.
    _, order, deliveries, history, orders, clauses = session(
        "SUP-01",
        [
            ("get_purchase_order", {"id": "PO-10066"}),
            ("get_deliveries", {"purchase_order_id": "PO-10066"}),
            ("search_invoice_history", {"invoice_number": "HSE-256780"}),
            ("find_purchase_orders", {"sku": "NB-BAG-NY"}),
            ("search_contract", {"query": "NB-BAG-NY laundry bag", "as_of": "2026-01-19"}),
        ],
    )

    for refused in (order, deliveries):
        assert refused.isError
        assert "has no purchase order" in text(refused)
    assert body(history)["invoices"] == []
    assert body(orders)["purchase_orders"] == []
    assert {c["contract_id"] for c in body(clauses)["clauses"]} == {"CON-1001"}


def test_bad_arguments_are_rejected(database_url: str) -> None:
    _, sku, query, day = session(
        "SUP-01",
        [
            ("find_purchase_orders", {"sku": "x' OR '1'='1"}),
            ("search_contract", {"query": "a" * 501, "as_of": "2026-01-01"}),
            ("search_contract", {"query": "freight", "as_of": "yesterday"}),
        ],
    )

    assert sku.isError and query.isError and day.isError


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM invoices",
        "SELECT * FROM reviews",
        "SELECT * FROM audit_log",
        "SELECT * FROM planted_errors",
        "INSERT INTO suppliers VALUES ('SUP-99', 'x')",
        "UPDATE purchase_orders SET lines = '[]'",
        "DELETE FROM past_invoices",
        "CREATE TABLE scratch (id int)",
    ],
)
def test_the_server_role_cannot_write_or_read_review_data(
    database_url: str, statement: str
) -> None:
    with psycopg.connect(Settings().database_ro_url, autocommit=True) as conn:
        # The session default can be switched off; the missing grants are what must hold.
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement.encode())
