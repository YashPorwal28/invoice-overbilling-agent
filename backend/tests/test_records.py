import json
from decimal import Decimal
from pathlib import Path

import psycopg

from overbilling import records

RECORDS = json.loads((Path(__file__).parents[2] / "data" / "v1" / "records.json").read_text())
# an order with two lines of different quantities, and a supplier it does not belong to
ORDER = next(
    order
    for order in RECORDS["purchase_orders"]
    if len(order["lines"]) > 1 and order["lines"][0]["quantity"] != order["lines"][1]["quantity"]
)
SUPPLIER = ORDER["supplier_id"]
OTHER = next(s["id"] for s in RECORDS["suppliers"] if s["id"] != SUPPLIER)


def test_purchase_order_is_found_by_a_loosely_written_reference(conn: psycopg.Connection) -> None:
    loose = ORDER["id"].lower().replace("-", " ")

    order = records.get_purchase_order(conn, loose, supplier_id=SUPPLIER)

    assert order is not None
    assert order.id == ORDER["id"]
    assert [(line.sku, line.quantity, line.unit_price) for line in order.lines] == [
        (line["sku"], Decimal(line["quantity"]), Decimal(line["unit_price"]))
        for line in ORDER["lines"]
    ]


def test_records_of_another_supplier_are_not_returned(conn: psycopg.Connection) -> None:
    billed = next(p for p in RECORDS["past_invoices"] if p["supplier_id"] == SUPPLIER)

    assert records.get_purchase_order(conn, ORDER["id"], supplier_id=OTHER) is None
    assert records.get_deliveries(conn, ORDER["id"], supplier_id=OTHER) == []
    order_id = billed["purchase_order_id"]
    assert records.past_invoices(conn, supplier_id=OTHER, purchase_order_id=order_id) == []
    assert records.get_clauses(conn, ["CON-1001#3.1"], supplier_id="SUP-02") == []


def test_orders_are_found_by_sku_and_quantity_on_one_line(conn: psycopg.Connection) -> None:
    first, second = ORDER["lines"][:2]

    def ids(sku: str, quantity: str) -> list[str]:
        found = records.find_purchase_orders(
            conn, supplier_id=SUPPLIER, sku=sku, quantity=Decimal(quantity), limit=1000
        )
        return [order.id for order in found]

    assert ORDER["id"] in ids(first["sku"], first["quantity"])
    # the second quantity is on the same order, but on the other line
    assert ORDER["id"] not in ids(first["sku"], second["quantity"])


def test_past_invoice_lookup_by_number(conn: psycopg.Connection) -> None:
    billed = RECORDS["past_invoices"][0]

    found = records.past_invoices(
        conn, supplier_id=billed["supplier_id"], invoice_number=billed["invoice_number"]
    )

    assert (billed["id"], Decimal(billed["total"])) in [(i.id, i.total) for i in found]
