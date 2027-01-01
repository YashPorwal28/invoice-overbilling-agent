import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from overbilling.baseline import case_for, check, match_supplier, normalise_reference
from overbilling.contract_pdf import ContractDocument, read_clauses
from overbilling.engine import CaseFile, assess
from overbilling.invoice_pdf import ParsedInvoice, read_invoice
from overbilling.matching import replacement_order
from overbilling.models import (
    Assessment,
    Clause,
    Decision,
    Delivery,
    GroundTruth,
    Invoice,
    PastInvoice,
    PurchaseOrder,
)

DATA = Path(__file__).parents[2] / "data" / "v1"
RECORDS = json.loads((DATA / "records.json").read_text())
TRUTH = [
    GroundTruth.model_validate(entry)
    for entry in json.loads((DATA / "truth" / "dev.json").read_text())
]
UNSOLVED: set[str] = set()


def run_dev() -> dict[str, tuple[Assessment, Decision]]:
    suppliers = {s["id"]: s["name"] for s in RECORDS["suppliers"]}
    orders = [PurchaseOrder.model_validate(x) for x in RECORDS["purchase_orders"]]
    deliveries = [Delivery.model_validate(x) for x in RECORDS["deliveries"]]
    past = [PastInvoice.model_validate(x) for x in RECORDS["past_invoices"]]
    documents = [ContractDocument.model_validate(x) for x in RECORDS["contract_documents"]]
    clauses: dict[str, list[Clause]] = defaultdict(list)

    results = {}
    for truth in TRUTH:
        parsed = read_invoice(DATA / "invoices" / f"{truth.invoice_id}.pdf")
        assert parsed.invoice is not None, truth.invoice_id
        case = case_for(parsed.invoice, suppliers, orders, deliveries, past)
        supplier = match_supplier(parsed.invoice.supplier_name, suppliers)
        assert supplier is not None, truth.invoice_id
        if supplier not in clauses:
            for document in documents:
                if document.supplier_id == supplier:
                    clauses[supplier] += read_clauses(DATA / document.pdf, document)
        results[truth.invoice_id] = check(parsed, clauses[supplier], case)
    return results


def test_dev_decisions_and_findings_match_truth() -> None:
    results = run_dev()
    wrong = {}
    for truth in TRUTH:
        assessment, decision = results[truth.invoice_id]
        found = sorted((f.error_type, f.line_no or 0, f.overbilled) for f in assessment.findings)
        planted = sorted((e.error_type, e.line_no or 0, e.overbilled) for e in truth.errors)
        if (decision, found, assessment.overbilled) != (
            truth.expected_decision,
            planted,
            truth.overbilled,
        ):
            wrong[truth.invoice_id] = (truth.scenario, decision, found, planted)
    assert set(wrong) == UNSOLVED, wrong


def test_references_match_only_up_to_spacing_and_prefix() -> None:
    assert normalise_reference("po 38901") == normalise_reference("PO-38901") == "38901"
    assert normalise_reference("#38901") == "38901"
    assert normalise_reference("PO/38901") == normalise_reference("(po_38901)") == "38901"
    assert normalise_reference("PO-38910") != "38901"
    assert match_supplier("ACME  supplies, ltd.", {"S1": "Acme Supplies Ltd"}) == "S1"
    assert match_supplier("Acme Supply Ltd", {"S1": "Acme Supplies Ltd"}) is None


def test_an_unreadable_invoice_is_an_open_question() -> None:
    parsed = ParsedInvoice(
        invoice=None, missing=["total"], totals_agree=False, line_boxes=[], text="", pages=1
    )
    assessment, decision = check(parsed, [], CaseFile(None, [], []))
    assert decision is Decision.INSUFFICIENT_EVIDENCE
    assert [q.code for q in assessment.open_questions] == ["unreadable_invoice"]


def order(number: str, ordered: int, delivered: int) -> tuple[PurchaseOrder, Delivery]:
    line = {"line_no": 1, "sku": "WD-1", "description": "Widget", "quantity": str(ordered)}
    made = PurchaseOrder.model_validate(
        {
            "id": number,
            "supplier_id": "S1",
            "contract_id": "C1",
            "order_date": "2026-01-05",
            "lines": [line | {"unit_price": "5.00"}],
        }
    )
    received = Delivery.model_validate(
        {
            "id": f"DN-{number}",
            "purchase_order_id": number,
            "delivered_on": "2026-02-01",
            "note": "",
            "lines": [{"sku": "WD-1", "quantity": str(delivered)}],
        }
    )
    return made, received


def billed_ten() -> Invoice:
    return Invoice.model_validate(
        {
            "invoice_number": "A-7",
            "supplier_name": "Acme Ltd",
            "invoice_date": "2026-03-04",
            "po_reference": "PO-9",
            "currency": "USD",
            "lines": [
                {
                    "line_no": 1,
                    "kind": "goods",
                    "sku": "WD-1",
                    "description": "Widget",
                    "quantity": "10",
                    "unit": "each",
                    "unit_price": "5.00",
                    "amount": "50.00",
                }
            ],
            "subtotal": "50.00",
            "tax_rate_percent": "0",
            "tax": "0",
            "total": "50.00",
        }
    )


def test_a_wrong_reference_with_a_short_delivery_is_charged_only_the_shortfall() -> None:
    other, other_delivery = order("PO-9", 10, 10)
    bolts = other.lines[0].model_copy(update={"sku": "BT-1"})
    cited = other.model_copy(update={"lines": [bolts]})
    right, received = order("PO-1", 10, 8)

    case = case_for(
        billed_ten(), {"S1": "Acme Ltd"}, [cited, right], [other_delivery, received], []
    )
    findings = assess(billed_ten(), [], {}, case).findings

    assert [(f.error_type, f.overbilled) for f in findings] == [
        ("quantity_above_delivery", Decimal("10.00"))
    ]


def test_a_rebill_under_another_order_number_stays_on_the_cited_one() -> None:
    right, received = order("PO-1", 10, 10)
    invoice = billed_ten()
    paid = PastInvoice.model_validate(
        {
            "id": "PI-1",
            "supplier_id": "S1",
            "invoice_number": "A-1",
            "invoice_date": "2026-02-10",
            "purchase_order_id": "PO-7",
            "total": "50.00",
            "lines": [line.model_dump() for line in invoice.lines],
        }
    )
    case = case_for(invoice, {"S1": "Acme Ltd"}, [right], [received], [paid])

    assert case.order is None


def test_another_order_is_taken_only_if_one_alone_fits_best() -> None:
    invoice = billed_ten()

    def chosen(*made: tuple[PurchaseOrder, Delivery], duplicate: bool = False) -> str | None:
        orders, deliveries = [o for o, _ in made], [d for _, d in made]
        return replacement_order(invoice, None, duplicate, orders, deliveries, [])

    exact, larger, short = order("PO-1", 10, 10), order("PO-2", 40, 40), order("PO-3", 10, 4)
    assert chosen(exact, larger, short) == "PO-1"
    assert chosen(exact, order("PO-4", 10, 10)) is None
    assert chosen(short) == "PO-3"
    assert chosen(short, order("PO-5", 40, 4)) == "PO-3"
    assert chosen(exact, duplicate=True) is None
    # one order matches the quantities and another covers them: no single answer
    assert chosen(short, larger) is None
    assert replacement_order(invoice, larger[0], False, [exact[0]], [exact[1]], []) is None


def test_a_fully_billed_order_ranks_below_one_with_goods_left_to_bill() -> None:
    spent, spent_delivery = order("PO-1", 10, 10)
    partly, partly_delivery = order("PO-2", 40, 40)
    paid = PastInvoice.model_validate(
        {
            "id": "PI-1",
            "supplier_id": "S1",
            "invoice_number": "A-1",
            "invoice_date": "2026-02-10",
            "purchase_order_id": "PO-1",
            "total": "60.00",
            "lines": [billed_ten().lines[0].model_dump() | {"quantity": "12", "amount": "60.00"}],
        }
    )

    chosen = replacement_order(
        billed_ten(), None, False, [spent, partly], [spent_delivery, partly_delivery], [paid]
    )

    assert chosen == "PO-2"
