import json
from collections import defaultdict
from pathlib import Path

from overbilling.baseline import case_for, check, match_supplier, normalise_reference
from overbilling.contract_pdf import ContractDocument, read_clauses
from overbilling.engine import CaseFile
from overbilling.invoice_pdf import ParsedInvoice, read_invoice
from overbilling.models import (
    Assessment,
    Clause,
    Decision,
    Delivery,
    GroundTruth,
    PastInvoice,
    PurchaseOrder,
)

DATA = Path(__file__).parents[2] / "data" / "v1"
RECORDS = json.loads((DATA / "records.json").read_text())
TRUTH = [
    GroundTruth.model_validate(entry)
    for entry in json.loads((DATA / "truth" / "dev.json").read_text())
]
UNSOLVED = {
    # The order printed is wrong. Finding the right one takes more than exact matching.
    "INV-0030",
    "INV-0044",
    "INV-0047",
    # CON-1005#2.4 prints its first quantity break as "4.000E+4", which is not read as a number.
    "INV-0075",
    "INV-0115",
    "INV-0164",
}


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
