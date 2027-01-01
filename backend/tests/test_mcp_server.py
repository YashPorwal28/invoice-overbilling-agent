import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent

from overbilling.mcp_server import RESULT_LIMIT, _page
from overbilling.settings import Settings

RECORDS = json.loads((Path(__file__).parents[2] / "data" / "v1" / "records.json").read_text())
ORDER = next(
    order
    for order in RECORDS["purchase_orders"]
    if any(d["purchase_order_id"] == order["id"] for d in RECORDS["deliveries"])
)
SUPPLIER = ORDER["supplier_id"]
LINE = ORDER["lines"][0]
CONTRACTS = {d["supplier_id"]: d["contract_id"] for d in RECORDS["contract_documents"]}
BILLED = next(p for p in RECORDS["past_invoices"] if p["supplier_id"] == SUPPLIER)
OTHER = next(key for key in CONTRACTS if key != SUPPLIER)
SEARCH = {"query": f"{LINE['sku']} {LINE['description']}", "as_of": ORDER["order_date"]}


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
        SUPPLIER,
        [
            ("find_purchase_orders", {"sku": LINE["sku"], "quantity": LINE["quantity"]}),
            ("get_purchase_order", {"id": ORDER["id"].lower().replace("-", "")}),
            ("get_deliveries", {"purchase_order_id": ORDER["id"]}),
            ("search_invoice_history", {}),
            ("search_contract", SEARCH),
        ],
    )

    assert tools == {
        "find_purchase_orders",
        "get_purchase_order",
        "get_deliveries",
        "search_invoice_history",
        "search_contract",
    }
    assert ORDER["id"] in [o["id"] for o in body(orders)["purchase_orders"]]
    assert body(order)["lines"][0]["unit_price"] == LINE["unit_price"]
    assert all("note_untrusted" in d and "note" not in d for d in body(deliveries)["deliveries"])
    assert len(body(history)["invoices"]) <= 20
    assert {c["contract_id"] for c in body(clauses)["clauses"]} == {CONTRACTS[SUPPLIER]}


def test_another_suppliers_records_cannot_be_read(database_url: str) -> None:
    _, order, deliveries, history, orders, clauses = session(
        OTHER,
        [
            ("get_purchase_order", {"id": ORDER["id"]}),
            ("get_deliveries", {"purchase_order_id": ORDER["id"]}),
            ("search_invoice_history", {"invoice_number": BILLED["invoice_number"]}),
            ("find_purchase_orders", {"sku": LINE["sku"]}),
            ("search_contract", SEARCH),
        ],
    )

    for refused in (order, deliveries):
        assert refused.isError
        assert "has no purchase order" in text(refused)
    assert body(history)["invoices"] == []
    assert body(orders)["purchase_orders"] == []
    assert {c["contract_id"] for c in body(clauses)["clauses"]} <= {CONTRACTS[OTHER]}


def test_a_result_that_is_too_long_loses_whole_items(database_url: str) -> None:
    result = _page([{"id": i, "text": "x" * 1000} for i in range(19)], "clauses")

    assert result["truncated"]
    assert 0 < len(result["clauses"]) < 19
    assert len(json.dumps(result, indent=2)) <= RESULT_LIMIT
    assert result["clauses"][-1]["text"] == "x" * 1000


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
