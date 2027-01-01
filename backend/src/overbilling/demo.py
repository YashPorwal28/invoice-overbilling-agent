"""Break this invoice: plant one known error on a copy of a checked invoice.

What was planted goes to planted_errors, which the pipeline never reads. The copy's id and file
name say nothing about it.
"""

import hashlib
import logging
import random
import re
import uuid
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import TypeAdapter

from overbilling import records
from overbilling.baseline import normalise_reference
from overbilling.clause_patterns import read_clause
from overbilling.datagen.layouts_dev import LAYOUTS as DEV_LAYOUTS
from overbilling.datagen.plant import plant
from overbilling.datagen.render import render_invoice
from overbilling.datagen.suppliers import SUPPLIERS
from overbilling.models import (
    Clause,
    Delivery,
    ErrorType,
    Invoice,
    PastInvoice,
    PlantedError,
    PurchaseOrder,
    Rule,
)
from overbilling.pipeline import NotFound, execute_run, start_run
from overbilling.settings import ROOT, Settings

log = logging.getLogger(__name__)

# Uploaded and broken PDFs. Their pdf_path is absolute, so data_dir / pdf_path leaves it as it is.
UPLOADS = ROOT / "var" / "uploads"
RULES: TypeAdapter[list[Rule]] = TypeAdapter(list[Rule])


class NotBreakable(Exception):
    pass


@dataclass(frozen=True)
class Source:
    invoice: Invoice
    supplier_id: str
    rules: list[Rule]
    clauses: dict[str, Clause]
    order: PurchaseOrder
    deliveries: list[Delivery]
    past_invoices: list[PastInvoice]

    def plant(self, error_type: ErrorType, number: str) -> tuple[Invoice, PlantedError] | None:
        # seeded, so what breakable() offers is what break_invoice() can make
        rng = random.Random(f"{self.invoice.invoice_number}:{error_type}")
        invoice = self.invoice.model_copy(update={"invoice_number": number})
        return plant(
            invoice,
            error_type,
            self.rules,
            self.clauses,
            self.order,
            self.deliveries,
            self.past_invoices,
            rng,
        )


def order_of(
    conn: psycopg.Connection,
    supplier_id: str,
    invoice: Invoice,
    investigation: dict[str, Any] | None,
) -> PurchaseOrder | None:
    """The purchase order the check was made against."""
    reference = (investigation or {}).get("proposed_po") or invoice.po_reference or ""
    bare = normalise_reference(reference)
    for wanted in (reference, f"PO{bare}") if bare else ():
        order = records.get_purchase_order(conn, wanted, supplier_id=supplier_id)
        if order:
            return order
    return None


def _contract_clauses(conn: psycopg.Connection, order: PurchaseOrder) -> list[Clause]:
    ids = conn.execute(
        "SELECT id FROM clauses WHERE contract_id = %s", (order.contract_id,)
    ).fetchall()
    return records.get_clauses(conn, [row[0] for row in ids], supplier_id=order.supplier_id)


def _source(conn: psycopg.Connection, invoice_id: str) -> Source:
    row = conn.execute(
        """
        SELECT i.origin, i.split, i.supplier_id, i.extracted,
               r.status, r.decision, r.rules, r.investigation
        FROM invoices i
        LEFT JOIN LATERAL (
            SELECT * FROM runs WHERE invoice_id = i.id ORDER BY started_at DESC, id LIMIT 1
        ) r ON true
        WHERE i.id = %s
        """,
        (invoice_id,),
    ).fetchone()
    if not row:
        raise NotFound(f"No invoice {invoice_id}")
    origin, split, supplier_id, extracted, status, decision, rules, investigation = row
    if split == "heldout":
        raise NotBreakable("Held-out invoices are kept for measurement and are not copied.")
    if origin == "broken":
        raise NotBreakable("This is already a test copy. Break the original instead.")
    if status not in ("awaiting_review", "completed"):
        raise NotBreakable("Check this invoice first.")
    if decision != "approve" or not extracted or not supplier_id:
        raise NotBreakable("Only an invoice that passed its check can be broken.")

    invoice = Invoice.model_validate(extracted)
    order = order_of(conn, supplier_id, invoice, investigation)
    if not order:
        raise NotBreakable("The purchase order of this invoice is not on record.")
    used = RULES.validate_python(rules or [])
    read = {rule.clause_id for rule in used}
    clauses = _contract_clauses(conn, order)
    # the run reads ended and replaced terms only when a price looks wrong
    for clause in clauses:
        if clause.id not in read and clause.effective_from <= invoice.invoice_date:
            used += read_clause(clause).rules
    return Source(
        # a mistyped order number on the original would be a second thing for the check to solve
        # and the footer text read from the page would be printed twice
        invoice.model_copy(update={"po_reference": order.id, "notes": ""}),
        supplier_id,
        used,
        {clause.id: clause for clause in clauses},
        order,
        records.get_deliveries(conn, order.id, supplier_id=supplier_id),
        records.past_invoices(conn, supplier_id=supplier_id),
    )


def breakable(conn: psycopg.Connection, invoice_id: str) -> list[ErrorType]:
    try:
        source = _source(conn, invoice_id)
    except NotBreakable:
        return []
    number = source.invoice.invoice_number
    return [error for error in ErrorType if source.plant(error, number)]


def _unused_number(conn: psycopg.Connection, source: Source) -> str:
    """The original number with other digits at the end, so it reads like the supplier's own."""
    rows = conn.execute(
        "SELECT invoice_number FROM past_invoices WHERE supplier_id = %(supplier)s"
        " UNION SELECT extracted->>'invoice_number' FROM invoices WHERE supplier_id = %(supplier)s",
        {"supplier": source.supplier_id},
    ).fetchall()
    taken = {row[0] for row in rows}
    original = source.invoice.invoice_number
    digits = re.search(r"\d*$", original)
    assert digits
    stem, width = original[: digits.start()], max(len(digits[0]), 4)
    while (number := f"{stem}{random.randrange(10**width):0{width}}") in taken:
        pass
    return number


def _layout(supplier_id: str) -> str:
    own = next((s.layout for s in SUPPLIERS if s.id == supplier_id), "")
    return own if own in DEV_LAYOUTS else "banded"


def break_invoice(pool: ConnectionPool, invoice_id: str, error_type: ErrorType) -> tuple[str, UUID]:
    """Writes the broken copy and starts its run. The caller executes the run."""
    with pool.connection() as conn:
        source = _source(conn, invoice_id)
        planted = source.plant(error_type, _unused_number(conn, source))
    if not planted:
        raise ValueError(f"The terms of this invoice allow no {error_type.replace('_', ' ')}.")
    invoice, error = planted

    copy_id = f"BRK-{uuid.uuid4().hex[:10]}"
    UPLOADS.mkdir(parents=True, exist_ok=True)
    pdf = UPLOADS / f"{copy_id}.pdf"
    render_invoice(invoice, _layout(source.supplier_id), pdf)
    with pool.connection() as conn, conn.transaction():
        conn.execute(
            "INSERT INTO invoices (id, origin, pdf_path, sha256) VALUES (%s, 'broken', %s, %s)",
            (copy_id, str(pdf.resolve()), hashlib.sha256(pdf.read_bytes()).hexdigest()),
        )
        conn.execute(
            "INSERT INTO planted_errors (invoice_id, source_invoice_id, error_type, line_no,"
            " overbilled) VALUES (%s, %s, %s, %s, %s)",
            (copy_id, invoice_id, error.error_type, error.line_no, error.overbilled),
        )
        conn.execute(
            "INSERT INTO audit_log (invoice_id, event, actor, payload)"
            " VALUES (%s, 'test_copy_created', 'demo', %s)",
            (copy_id, Jsonb({"source_invoice_id": invoice_id})),
        )
    return copy_id, start_run(pool, copy_id)


def check_some(pool: ConnectionPool, limit: int) -> int:
    """Checks the first `limit` dev invoices of the dataset that are still unchecked.

    For filling the queue on first start. Running it again checks nothing further.
    """
    if Settings().provider != "scripted":
        log.warning("demo checks skipped: they would call a paid model for every invoice")
        return 0
    with pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT id FROM (
                SELECT id, status FROM invoices WHERE origin = 'dataset' AND split = 'dev'
                ORDER BY id LIMIT %s
            ) first WHERE status = 'received' ORDER BY id
            """,
            (limit,),
        ).fetchall()
    for (invoice_id,) in rows:
        execute_run(pool, start_run(pool, invoice_id))
    return len(rows)
