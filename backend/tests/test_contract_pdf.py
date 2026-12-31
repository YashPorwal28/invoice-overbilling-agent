import json
from datetime import date
from pathlib import Path

from overbilling.contract_pdf import ContractDocument, read_clauses

DATA = Path(__file__).parents[2] / "data" / "v1"


def clauses(document_id: str) -> dict[str, str]:
    records = json.loads((DATA / "records.json").read_text())
    entry = next(d for d in records["contract_documents"] if d["id"] == document_id)
    document = ContractDocument.model_validate(entry)
    return {c.section: c.text for c in read_clauses(DATA / document.pdf, document)}


def test_clauses_run_across_the_page_break_without_footers() -> None:
    texts = clauses("CON-1001")
    assert list(texts)[:4] == ["1.1", "1.2", "1.3", "2.1"]
    assert list(texts)[-1] == "5.4"
    assert texts["2.1"] == (
        "The unit price of Double-wall carton 430x310x250 (item PK-CTN-430) is USD 2.35 per unit. "
        "The price is exclusive of sales tax."
    )
    assert texts["4.2"].startswith("The Supplier may add a fuel surcharge of no more than 4%")
    assert not any("Commercial in confidence" in t or "Page" in t for t in texts.values())


def test_amendment_carries_its_dates_and_number() -> None:
    records = json.loads((DATA / "records.json").read_text())
    entry = next(d for d in records["contract_documents"] if d["id"] == "CON-1001-A2")
    document = ContractDocument.model_validate(entry)
    first = read_clauses(DATA / document.pdf, document)[0]
    assert (first.id, first.amendment_no, first.heading) == (
        "CON-1001-A2#1.1",
        2,
        "Rate for PK-MAIL-C4",
    )
    assert (first.effective_from, first.effective_to) == (date(2025, 11, 1), date(2026, 1, 31))
