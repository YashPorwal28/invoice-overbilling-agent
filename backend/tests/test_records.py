from decimal import Decimal

import psycopg

from overbilling import records


def test_purchase_order_is_found_by_a_loosely_written_reference(conn: psycopg.Connection) -> None:
    order = records.get_purchase_order(conn, "po 10066", supplier_id="SUP-12")

    assert order is not None
    assert order.id == "PO-10066"
    assert [(line.sku, line.quantity, line.unit_price) for line in order.lines] == [
        ("NB-BAG-NY", Decimal("70"), Decimal("4.30")),
        ("NB-SHT-KG", Decimal("440"), Decimal("1.45")),
    ]


def test_records_of_another_supplier_are_not_returned(conn: psycopg.Connection) -> None:
    assert records.get_purchase_order(conn, "PO-10066", supplier_id="SUP-01") is None
    assert records.get_deliveries(conn, "PO-10066", supplier_id="SUP-01") == []
    assert records.past_invoices(conn, supplier_id="SUP-01", purchase_order_id="PO-80566") == []
    assert records.get_clauses(conn, ["CON-1001#3.1"], supplier_id="SUP-02") == []


def test_orders_are_found_by_sku_and_quantity_on_one_line(conn: psycopg.Connection) -> None:
    def ids(sku: str, quantity: str) -> list[str]:
        found = records.find_purchase_orders(
            conn, supplier_id="SUP-12", sku=sku, quantity=Decimal(quantity)
        )
        return [order.id for order in found]

    assert "PO-10066" in ids("NB-BAG-NY", "70")
    # 440 is on the same order, but on the other line.
    assert "PO-10066" not in ids("NB-BAG-NY", "440")


def test_past_invoice_lookup_by_number(conn: psycopg.Connection) -> None:
    [invoice] = records.past_invoices(conn, supplier_id="SUP-08", invoice_number="HSE-256780")

    assert (invoice.id, invoice.total) == ("LED-10199", Decimal("825.00"))
    assert sum(line.amount for line in invoice.lines) == Decimal("825.00")
