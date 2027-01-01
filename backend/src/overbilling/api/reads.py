"""The queries behind the GET endpoints."""

import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from overbilling import demo, records
from overbilling.api.documents import page_count
from overbilling.api.schemas import (
    AuditEntry,
    InvoiceDetail,
    InvoiceList,
    InvoiceRow,
    Planted,
    Run,
    StoredReview,
    Supplier,
    TraceStep,
)
from overbilling.datagen.suppliers import SUPPLIERS
from overbilling.invoice_pdf import LineBox, boxes_for
from overbilling.models import Invoice
from overbilling.pipeline import NotFound
from overbilling.settings import Settings

HELD_OUT = {supplier.id for supplier in SUPPLIERS if supplier.split == "heldout"}

# Every invoice with the outcome of its latest run.
ROWS: LiteralString = """
    SELECT i.id, i.split, i.origin, i.status, i.created_at, i.supplier_id, s.name AS supplier_name,
           i.extracted->>'invoice_number' AS invoice_number,
           i.extracted->>'invoice_date' AS invoice_date,
           coalesce(i.extracted->>'currency', 'USD') AS currency,
           i.extracted->>'total' AS total,
           r.decision, r.assessment->>'overbilled' AS overbilled,
           ARRAY(
               SELECT DISTINCT f->>'error_type'
               FROM jsonb_array_elements(r.assessment->'findings') AS f ORDER BY 1
           ) AS error_types,
           r.provider, r.id AS run_id
    FROM invoices i
    LEFT JOIN suppliers s ON s.id = i.supplier_id
    LEFT JOIN LATERAL (
        SELECT * FROM runs WHERE invoice_id = i.id ORDER BY started_at DESC, id LIMIT 1
    ) r ON true
"""

# held-out invoices are kept for measurement and stay out of the working queue
FILTERS: LiteralString = """
    WHERE split IS DISTINCT FROM 'heldout'
      AND (%(decision)s::text IS NULL OR decision = %(decision)s)
      AND (%(supplier)s::text IS NULL OR supplier_id = %(supplier)s)
      AND (%(error_type)s::text IS NULL OR %(error_type)s = ANY(error_types))
      AND (%(origin)s::text IS NULL OR origin = %(origin)s)
      AND (%(q)s::text IS NULL
           OR position(lower(%(q)s) in
                       lower(concat_ws(' ', id, invoice_number, supplier_name))) > 0)
"""


def _query(
    conn: psycopg.Connection, query: LiteralString, params: dict[str, Any]
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(query, params).fetchall()


def _row(row: dict[str, Any]) -> InvoiceRow:
    supplier = None
    if row["supplier_id"]:
        supplier = Supplier(id=row["supplier_id"], name=row["supplier_name"])
    return InvoiceRow.model_validate(
        {name: row[name] for name in InvoiceRow.model_fields if name != "supplier"}
        | {"supplier": supplier}
    )


def invoice_row(conn: psycopg.Connection, invoice_id: str) -> InvoiceRow:
    rows = _query(conn, f"{ROWS} WHERE i.id = %(id)s", {"id": invoice_id})
    if not rows:
        raise NotFound(f"No invoice {invoice_id}")
    return _row(rows[0])


def _queue_suppliers(conn: psycopg.Connection) -> list[Supplier]:
    """Without those that only the held-out invoices name, unless one is in the queue."""
    queued = {
        row[0]
        for row in conn.execute(
            "SELECT supplier_id FROM invoices WHERE split IS DISTINCT FROM 'heldout'"
        )
    }
    return [
        Supplier(id=key, name=name)
        for key, name in records.suppliers(conn).items()
        if key not in HELD_OUT or key in queued
    ]


def invoice_list(
    conn: psycopg.Connection,
    filters: dict[str, str | None],
    status: str | None,
    limit: int,
    offset: int,
) -> InvoiceList:
    counts = {
        row["status"]: row["n"]
        for row in _query(
            conn,
            f"SELECT status, count(*) AS n FROM ({ROWS}) rows {FILTERS} GROUP BY status",
            filters,
        )
    }
    page = _query(
        conn,
        f"""
        SELECT * FROM ({ROWS}) rows {FILTERS}
          AND (%(status)s::text IS NULL OR status = %(status)s)
        ORDER BY created_at DESC, id LIMIT %(limit)s OFFSET %(offset)s
        """,
        filters | {"status": status, "limit": limit, "offset": offset},
    )
    return InvoiceList(
        items=[_row(row) for row in page],
        total=counts.get(status, 0) if status else sum(counts.values()),
        counts=counts,
        suppliers=_queue_suppliers(conn),
    )


def run(conn: psycopg.Connection, run_id: UUID) -> Run:
    found = _query(
        conn,
        """
        SELECT r.*, i.supplier_id,
               coalesce(t.cost_usd, 0) AS cost_usd, coalesce(t.latency_ms, 0) AS latency_ms
        FROM runs r
        JOIN invoices i ON i.id = r.invoice_id
        -- the steps without a model are the graph's nodes, which contain the model calls
        LEFT JOIN LATERAL (
            SELECT sum(cost_usd) AS cost_usd,
                   sum(latency_ms) FILTER (WHERE model IS NULL) AS latency_ms
            FROM trace_steps WHERE run_id = r.id
        ) t ON true
        WHERE r.id = %(id)s
        """,
        {"id": run_id},
    )
    if not found:
        raise NotFound(f"No run {run_id}")
    row = found[0]
    rules = row["rules"] or []
    assessment = row["assessment"]
    cited = {rule["clause_id"] for rule in rules}
    if assessment:
        for item in [*assessment["findings"], *assessment["open_questions"]]:
            if item["clause_id"]:
                cited.add(item["clause_id"])
    clauses = records.get_clauses(conn, sorted(cited), supplier_id=row["supplier_id"])
    reviews = _query(conn, "SELECT * FROM reviews WHERE run_id = %(id)s", {"id": run_id})
    return Run.model_validate(
        {name: row[name] for name in Run.model_fields if name not in ("clauses", "review")}
        | {
            "rules": rules,
            "clauses": {clause.id: clause for clause in clauses},
            "review": StoredReview.model_validate(reviews[0], from_attributes=False)
            if reviews
            else None,
        }
    )


_PARSING = threading.Lock()


@lru_cache(maxsize=256)
def _cached_boxes(pdf: Path, extracted: str) -> list[LineBox]:
    return boxes_for(pdf, Invoice.model_validate_json(extracted))


def _line_boxes(pdf: Path, extracted: Invoice) -> list[LineBox]:
    # one file at a time: many pages open at once would each parse it again
    with _PARSING:
        return _cached_boxes(pdf, extracted.model_dump_json())


def invoice_detail(conn: psycopg.Connection, invoice_id: str) -> InvoiceDetail:
    row = invoice_row(conn, invoice_id)
    stored = conn.execute(
        "SELECT pdf_path, extracted FROM invoices WHERE id = %s", (invoice_id,)
    ).fetchone()
    assert stored
    pdf = Settings().data_dir / stored[0]
    extracted = Invoice.model_validate(stored[1]) if stored[1] else None
    pages = page_count(pdf)
    latest = run(conn, row.run_id) if row.run_id else None

    order = None
    if extracted and row.supplier:
        investigation = latest.investigation if latest else None
        order = demo.order_of(
            conn,
            row.supplier.id,
            extracted,
            investigation.model_dump() if investigation else None,
        )
    deliveries = (
        records.get_deliveries(conn, order.id, supplier_id=order.supplier_id) if order else []
    )
    planted = _query(conn, "SELECT * FROM planted_errors WHERE invoice_id = %(id)s", {"id": row.id})
    return InvoiceDetail(
        invoice=row,
        extracted=extracted,
        pages=pages,
        line_boxes=_line_boxes(pdf, extracted) if extracted and pages else [],
        order=order,
        deliveries=deliveries,
        planted=Planted.model_validate(planted[0], extra="ignore") if planted else None,
        run=latest,
    )


def pdf_path(conn: psycopg.Connection, invoice_id: str) -> str:
    row = conn.execute("SELECT pdf_path FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
    if not row:
        raise NotFound(f"No invoice {invoice_id}")
    return str(row[0])


def audit_entries(conn: psycopg.Connection, invoice_id: str) -> list[AuditEntry]:
    pdf_path(conn, invoice_id)
    rows = _query(
        conn, "SELECT * FROM audit_log WHERE invoice_id = %(id)s ORDER BY id", {"id": invoice_id}
    )
    return [AuditEntry.model_validate(row, extra="ignore") for row in rows]


def trace(conn: psycopg.Connection, run_id: UUID) -> list[TraceStep]:
    if not conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,)).fetchone():
        raise NotFound(f"No run {run_id}")
    rows = _query(
        conn, "SELECT * FROM trace_steps WHERE run_id = %(id)s ORDER BY seq", {"id": run_id}
    )
    return [TraceStep.model_validate(row, extra="ignore") for row in rows]
