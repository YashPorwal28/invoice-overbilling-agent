"""The rules-only check: code reads the invoice and every clause, the engine does the sums."""

import re
from decimal import Decimal

from overbilling.clause_patterns import read_clause
from overbilling.engine import CaseFile, assess, decide, normalise_name
from overbilling.invoice_pdf import ParsedInvoice
from overbilling.matching import replacement_order
from overbilling.models import (
    Assessment,
    Clause,
    Decision,
    Delivery,
    ErrorType,
    Invoice,
    OpenQuestion,
    PastInvoice,
    PurchaseOrder,
)


def match_supplier(name: str, suppliers: dict[str, str]) -> str | None:
    """The id of the supplier with this name, given names by id."""
    wanted = normalise_name(name)
    return next((key for key, known in suppliers.items() if normalise_name(known) == wanted), None)


def normalise_reference(reference: str) -> str:
    # the same characters records.get_purchase_order ignores
    bare = re.sub(r"[^A-Z0-9]", "", reference.upper())
    return bare.removeprefix("PO")


def case_for(
    invoice: Invoice,
    suppliers: dict[str, str],
    orders: list[PurchaseOrder],
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
) -> CaseFile:
    """Picks out of the records what this invoice is to be checked against."""
    supplier_id = match_supplier(invoice.supplier_name, suppliers)
    wanted = normalise_reference(invoice.po_reference or "")
    order = next(
        (
            o
            for o in orders
            if o.supplier_id == supplier_id and wanted and normalise_reference(o.id) == wanted
        ),
        None,
    )
    own_orders = [o for o in orders if o.supplier_id == supplier_id]
    past = [p for p in past_invoices if p.supplier_id == supplier_id]

    def case(order: PurchaseOrder | None) -> CaseFile:
        received = [d for d in deliveries if order and d.purchase_order_id == order.id]
        return CaseFile(order=order, deliveries=received, past_invoices=past)

    # no contract terms are needed to see that an invoice repeats another
    findings = assess(invoice, [], {}, case(order)).findings
    duplicate = any(f.error_type is ErrorType.DUPLICATE_INVOICE for f in findings)
    other = replacement_order(invoice, order, duplicate, own_orders, deliveries, past)
    return case(next((o for o in own_orders if o.id == other), order))


def check(
    parsed: ParsedInvoice, clauses: list[Clause], case: CaseFile
) -> tuple[Assessment, Decision]:
    """clauses is every clause of the supplier's contract, superseded and lapsed ones too."""
    invoice = parsed.invoice
    if invoice is None:
        question = OpenQuestion(
            code="unreadable_invoice", detail=f"Could not read: {', '.join(parsed.missing)}."
        )
        zero = Decimal("0.00")
        nothing = Assessment(
            billed=zero, expected=zero, overbilled=zero, findings=[], open_questions=[question]
        )
        return nothing, decide(nothing)
    rules = [rule for clause in clauses for rule in read_clause(clause).rules]
    assessment = assess(invoice, rules, {c.id: c for c in clauses}, case)
    return assessment, decide(assessment)
