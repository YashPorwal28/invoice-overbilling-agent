"""SQL reads. Every query is limited to one supplier."""

from decimal import Decimal
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row

from overbilling.models import Clause, Delivery, PastInvoice, PurchaseOrder

CLAUSE_COLUMNS: LiteralString = """
    c.id, c.document_id, c.contract_id, c.supplier_id, d.kind AS document_kind, d.amendment_no,
    c.section, c.heading, c.body AS text, d.effective_from, d.effective_to
"""


def _rows(
    conn: psycopg.Connection, query: LiteralString, params: dict[str, Any]
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(query, params).fetchall()


def suppliers(conn: psycopg.Connection) -> dict[str, str]:
    """Supplier id to name. The one unscoped read: it is how a supplier is identified."""
    return dict(conn.execute("SELECT id, name FROM suppliers ORDER BY id").fetchall())


def get_purchase_order(
    conn: psycopg.Connection, reference: str, *, supplier_id: str
) -> PurchaseOrder | None:
    """Ignores case and punctuation, so "po 10066" finds PO-10066."""
    rows = _rows(
        conn,
        """
        SELECT * FROM purchase_orders
        WHERE supplier_id = %(supplier)s
          AND upper(regexp_replace(id, '[^a-zA-Z0-9]', '', 'g'))
              = upper(regexp_replace(%(reference)s, '[^a-zA-Z0-9]', '', 'g'))
        """,
        {"supplier": supplier_id, "reference": reference},
    )
    return PurchaseOrder.model_validate(rows[0]) if rows else None


def find_purchase_orders(
    conn: psycopg.Connection,
    *,
    supplier_id: str,
    sku: str | None = None,
    quantity: Decimal | None = None,
    limit: int = 20,
) -> list[PurchaseOrder]:
    """Newest first. sku and quantity must match on the same order line."""
    rows = _rows(
        conn,
        """
        SELECT * FROM purchase_orders p
        WHERE p.supplier_id = %(supplier)s
          AND EXISTS (
              SELECT FROM jsonb_array_elements(p.lines) AS line
              WHERE (%(sku)s::text IS NULL OR line->>'sku' = %(sku)s)
                AND (%(quantity)s::numeric IS NULL
                     OR (line->>'quantity')::numeric = %(quantity)s)
          )
        ORDER BY p.order_date DESC, p.id
        LIMIT %(limit)s
        """,
        {"supplier": supplier_id, "sku": sku, "quantity": quantity, "limit": limit},
    )
    return [PurchaseOrder.model_validate(row) for row in rows]


def get_deliveries(
    conn: psycopg.Connection, purchase_order_id: str, *, supplier_id: str
) -> list[Delivery]:
    rows = _rows(
        conn,
        """
        SELECT d.* FROM deliveries d
        JOIN purchase_orders p ON p.id = d.purchase_order_id
        WHERE p.supplier_id = %(supplier)s AND p.id = %(order)s
        ORDER BY d.delivered_on, d.id
        """,
        {"supplier": supplier_id, "order": purchase_order_id},
    )
    return [Delivery.model_validate(row) for row in rows]


def past_invoices(
    conn: psycopg.Connection,
    *,
    supplier_id: str,
    purchase_order_id: str | None = None,
    invoice_number: str | None = None,
    limit: int | None = None,
) -> list[PastInvoice]:
    """Newest first."""
    rows = _rows(
        conn,
        """
        SELECT * FROM past_invoices
        WHERE supplier_id = %(supplier)s
          AND (%(order)s::text IS NULL OR purchase_order_id = %(order)s)
          AND (%(number)s::text IS NULL OR invoice_number = %(number)s)
        ORDER BY invoice_date DESC, id
        LIMIT %(limit)s
        """,
        {
            "supplier": supplier_id,
            "order": purchase_order_id,
            "number": invoice_number,
            "limit": limit,
        },
    )
    return [PastInvoice.model_validate(row) for row in rows]


def get_clauses(
    conn: psycopg.Connection, clause_ids: list[str], *, supplier_id: str
) -> list[Clause]:
    rows = _rows(
        conn,
        f"""
        SELECT {CLAUSE_COLUMNS} FROM clauses c JOIN contract_documents d ON d.id = c.document_id
        WHERE c.supplier_id = %(supplier)s AND c.id = ANY(%(ids)s)
        ORDER BY c.id
        """,
        {"supplier": supplier_id, "ids": clause_ids},
    )
    return [Clause.model_validate(row) for row in rows]
