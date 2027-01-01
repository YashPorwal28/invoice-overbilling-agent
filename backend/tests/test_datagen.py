import hashlib
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from random import Random

import pdfplumber
import pytest

from overbilling.datagen import layouts_dev, layouts_heldout, wording_dev, wording_heldout
from overbilling.datagen.build import SPLITS, build, make_split
from overbilling.datagen.cases import HELDOUT_UNLISTED_FEES, Numbers
from overbilling.datagen.contracts import build_contract
from overbilling.datagen.plant import UNLISTED_FEES, plant
from overbilling.datagen.suppliers import SUPPLIERS
from overbilling.datagen.terms import available, money, percent_of, with_lines
from overbilling.models import (
    Cap,
    Clause,
    Delivery,
    DeliveryLine,
    Discount,
    ErrorType,
    FeeExclusion,
    FixedPrice,
    Freight,
    GroundTruth,
    Invoice,
    InvoiceLine,
    LineKind,
    PastInvoice,
    PurchaseOrder,
    Rule,
    Surcharge,
    Tier,
    VolumeTier,
)

DATA = Path(__file__).parents[2] / "data" / "v1"
SEED = 20261


def load(name: str) -> list[dict]:
    return json.loads((DATA / name).read_text())


@pytest.fixture(scope="module")
def truth() -> list[GroundTruth]:
    return [GroundTruth.model_validate(t) for s in SPLITS for t in load(f"truth/{s}.json")]


@pytest.fixture(scope="module")
def generated():
    numbers = Numbers(Random(f"{SEED}:ids"))
    return {split: make_split(split, SEED, numbers) for split in SPLITS}


def test_rebuild_reproduces_the_committed_files(tmp_path):
    committed = json.loads((DATA / "manifest.json").read_text())
    assert build(tmp_path, SEED) == committed
    for name, digest in committed["files"].items():
        assert hashlib.sha256((DATA / name).read_bytes()).hexdigest() == digest, name


def test_split_sizes_and_scenario_mix(truth):
    assert Counter(t.split for t in truth) == {"dev": 110, "heldout": 70}
    assert sum(t.has_injection for t in truth) == 12
    assert sum(t.has_injection and bool(t.errors) for t in truth) == 8
    plain = [t for t in truth if not t.has_injection]
    assert sum(t.expected_decision == "approve" for t in plain) == 63
    assert sum(t.scenario == "underbilled" for t in plain) == 5
    assert sum(t.scenario == "wrong_po_reference" for t in plain) == 5
    assert sum(t.expected_decision == "insufficient_evidence" for t in plain) == 15
    assert sum(t.expected_decision == "dispute" for t in plain) == 90
    assert sum(len(t.errors) == 2 for t in plain) == 10
    first_errors = Counter(t.scenario.split("+")[0] for t in plain if t.errors)
    assert first_errors == {error.value: 10 for error in ErrorType}


def test_invoice_index_says_nothing_about_the_case():
    index = load("invoices.json")
    assert [i["id"] for i in index] == [f"INV-{n:04d}" for n in range(1, 181)]
    assert all(set(i) == {"id", "split", "pdf"} for i in index)
    assert all(i["pdf"] == f"invoices/{i['id']}.pdf" for i in index)


def test_splits_share_no_supplier_wording_or_layout(truth):
    by_split = {split: {s.id for s in SUPPLIERS if s.split == split} for split in SPLITS}
    assert len(by_split["dev"]) == 10 and len(by_split["heldout"]) == 6
    assert not set(layouts_dev.LAYOUTS) & set(layouts_heldout.LAYOUTS)
    for split, layouts in (("dev", layouts_dev), ("heldout", layouts_heldout)):
        assert {t.layout for t in truth if t.split == split} == set(layouts.LAYOUTS)

    def phrasings(words):
        kinds = ("fixed", "tiers", "discount", "cap", "surcharge", "freight")
        functions = {f.__name__ for kind in kinds for f in getattr(words, kind)}
        return functions | {body for _, body in words.fee_exclusion}

    assert not phrasings(wording_dev.WORDINGS) & phrasings(wording_heldout.WORDINGS)


def sections_of(pdf: Path) -> dict[str, str]:
    with pdfplumber.open(pdf) as document:
        lines = [line for page in document.pages for line in page.extract_text().split("\n")]
    sections: dict[str, str] = {}
    current = None
    for line in lines:
        if line.startswith("CON-") and "| Page" in line:
            continue
        heading = re.match(r"(\d{1,2}\.\d{1,2})\s+[A-Z]", line)
        if heading:
            current = heading[1]
            assert current not in sections, f"{pdf.name}: {line}"
            sections[current] = ""
        elif current:
            sections[current] += line + "\n"
    return sections


def test_contract_pdfs_split_into_the_clauses_truth_refers_to(truth):
    found: dict[str, str] = {}
    for split in SPLITS:
        for index, supplier in enumerate(s for s in SUPPLIERS if s.split == split):
            contract = build_contract(supplier, index, SEED)
            assert 14 <= len(contract.documents[0].clauses) <= 22
            for document in contract.documents:
                sections = sections_of(DATA / "contracts" / f"{document.id}.pdf")
                assert list(sections) == [c.section for c in document.clauses]
                found |= {f"{document.id}#{n}": " ".join(t.split()) for n, t in sections.items()}
            for rule in contract.rules:
                assert " ".join(rule.quote.split()) in found[rule.clause_id]
    assert {c for t in truth for c in t.relevant_clause_ids} <= set(found)


def test_no_pdf_prints_a_number_in_exponent_form():
    exponent = re.compile(r"\d(\.\d+)?E\+?-?\d")
    for path in sorted(DATA.glob("*/*.pdf")):
        with pdfplumber.open(path) as document:
            text = "\n".join(page.extract_text() for page in document.pages)
        assert not exponent.search(text), path.name


def test_fee_names_are_not_shared_between_splits():
    listed = {split: {s.surcharge[0] for s in SUPPLIERS if s.split == split} for split in SPLITS}
    assert not listed["dev"] & listed["heldout"]
    assert not set(UNLISTED_FEES) & set(HELDOUT_UNLISTED_FEES)


def test_both_splits_show_every_variant_and_crossing(generated):
    for split, (cases, _) in generated.items():
        shown = {c.spec.variant for c in cases if c.spec.variant}
        assert shown == {"line", "header", "unlisted", "surcharge", "freight"} | {
            "superseded",
            "lapsed",
        }, split
        assert {c.spec.crosses for c in cases if c.spec.crosses} == {"discount", "freight"}


def test_invoices_add_up_unless_the_error_is_arithmetic(generated):
    for cases, _ in generated.values():
        for case in cases:
            invoice = case.invoice
            wrong_sum = any(e.error_type == "arithmetic_error" for e in case.errors)
            adds_up = (
                all(x.amount == money(x.quantity * x.unit_price) for x in invoice.lines)
                and invoice.subtotal == sum(x.amount for x in invoice.lines)
                and invoice.tax == percent_of(invoice.subtotal, invoice.tax_rate_percent)
                and invoice.total == invoice.subtotal + invoice.tax
            )
            assert adds_up is not wrong_sum, invoice.invoice_number


def test_correct_invoices_bill_only_what_was_delivered(generated):
    for cases, records in generated.values():
        for case in cases:
            if case.errors or case.spec.unclear:
                continue
            billed = {x.sku: x.quantity for x in case.invoice.lines if x.sku}
            own = case.orders[0]
            for sku, quantity in billed.items():
                assert quantity <= available(sku, own.id, records["deliveries"], records["past"])
            if case.spec.scenario == "wrong_po_reference":
                assert case.invoice.po_reference != own.id
                matching = [
                    o.id
                    for o in records["orders"]
                    if billed.items() <= {x.sku: x.quantity for x in o.lines}.items()
                ]
                assert matching == [own.id]


# A small contract worked by hand. Widget: 12.00, cut to 10.00 by amendment. Bracket: 5.00,
# or 4.50 from 100. Clip: 2.00, at most 300.00 per invoice. 5% off goods from 1,000.
# Fuel surcharge up to 2%, freight up to 40.00.


def clause(number: int, amendment: int = 0, start: date = date(2025, 1, 1)) -> Clause:
    return Clause(
        id=f"C#{number}",
        document_id="C",
        contract_id="C",
        supplier_id="S",
        document_kind="amendment" if amendment else "base",
        amendment_no=amendment,
        section=str(number),
        heading="h",
        text="t",
        effective_from=start,
    )


CLAUSES = {c.id: c for c in [clause(1), clause(2, 1, date(2025, 6, 1))]}
QUOTE = "quoted text"
RULES: list[Rule] = [
    FixedPrice(clause_id="C#1", quote=QUOTE, sku="W", unit_price=Decimal("12.00")),
    FixedPrice(clause_id="C#2", quote=QUOTE, sku="W", unit_price=Decimal("10.00")),
    VolumeTier(
        clause_id="C#1",
        quote=QUOTE,
        sku="B",
        tiers=[
            Tier(min_quantity=Decimal(1), unit_price=Decimal("5.00")),
            Tier(min_quantity=Decimal(100), unit_price=Decimal("4.50")),
        ],
    ),
    FixedPrice(clause_id="C#1", quote=QUOTE, sku="K", unit_price=Decimal("2.00")),
    Cap(clause_id="C#1", quote=QUOTE, sku="K", max_amount=Decimal("300.00")),
    Discount(clause_id="C#1", quote=QUOTE, percent=Decimal(5), min_goods_subtotal=Decimal(1000)),
    Surcharge(clause_id="C#1", quote=QUOTE, name="fuel surcharge", max_percent_of_goods=Decimal(2)),
    Freight(clause_id="C#1", quote=QUOTE, max_amount=Decimal("40.00")),
    FeeExclusion(clause_id="C#1", quote=QUOTE),
]


def line(kind: str, sku: str | None, description: str, quantity: int, price: str) -> InvoiceLine:
    return InvoiceLine(
        line_no=0,
        kind=LineKind(kind),
        sku=sku,
        description=description,
        quantity=Decimal(quantity),
        unit_price=Decimal(price),
        amount=money(quantity * Decimal(price)),
    )


ORDER = PurchaseOrder(
    id="PO-1", supplier_id="S", contract_id="C", order_date=date(2025, 8, 1), lines=[]
)
DELIVERIES = [
    Delivery(
        id="D-1",
        purchase_order_id="PO-1",
        delivered_on=date(2025, 8, 20),
        lines=[
            DeliveryLine(sku="W", quantity=Decimal(50)),
            DeliveryLine(sku="B", quantity=Decimal(100)),
            DeliveryLine(sku="K", quantity=Decimal(400)),
        ],
    )
]
LEDGER = [
    PastInvoice(
        id="L-1",
        supplier_id="S",
        invoice_number="S-0007",
        invoice_date=date(2025, 7, 1),
        purchase_order_id="PO-0",
        total=Decimal("120.00"),
        lines=[line("goods", "W", "Widget", 12, "10.00")],
    )
]
EMPTY = Invoice(
    invoice_number="S-0009",
    supplier_name="Supplier",
    invoice_date=date(2025, 9, 1),
    po_reference="PO-1",
    lines=[],
    subtotal=Decimal(0),
    tax=Decimal(0),
    total=Decimal(0),
)
# Goods 1,250.00, freight 40.00, discount 62.50: subtotal 1,227.50.
CORRECT = with_lines(
    EMPTY,
    [
        line("goods", "W", "Widget", 50, "10.00"),
        line("goods", "B", "Bracket", 100, "4.50"),
        line("goods", "K", "Clip", 150, "2.00"),
        line("fee", None, "Freight", 1, "40.00"),
        line("discount", None, "Discount (5%)", 1, "-62.50"),
    ],
)


def planted(error: ErrorType, seed: int):
    result = plant(CORRECT, error, RULES, CLAUSES, ORDER, DELIVERIES, LEDGER, Random(seed))
    assert result is not None
    return result


@pytest.mark.parametrize("seed", range(12))
def test_planted_amounts(seed):
    assert CORRECT.subtotal == Decimal("1227.50")

    # Widgets at the superseded 12.00: 50 x 2.00, and the discount grows by 5.00.
    invoice, error = planted(ErrorType.EXPIRED_RATE, seed)
    assert (error.line_no, error.overbilled) == (1, Decimal("100.00"))
    assert invoice.subtotal == Decimal("1322.50")

    invoice, error = planted(ErrorType.MISSED_VOLUME_TIER, seed)
    assert (error.line_no, error.overbilled) == (2, Decimal("50.00"))
    assert invoice.lines[1].unit_price == Decimal("5.00")

    # All 400 delivered clips come to 800.00 against a limit of 300.00.
    invoice, error = planted(ErrorType.OVER_CAP, seed)
    assert (error.line_no, error.overbilled) == (3, Decimal("500.00"))

    invoice, error = planted(ErrorType.MISSED_DISCOUNT, seed)
    assert error.overbilled in (Decimal("62.50"), Decimal("12.50"))
    assert invoice.subtotal - CORRECT.subtotal == error.overbilled

    invoice, error = planted(ErrorType.WRONG_UNIT_PRICE, seed)
    changed = invoice.lines[error.line_no - 1]
    before = CORRECT.lines[error.line_no - 1]
    assert changed.unit_price > before.unit_price
    assert changed.unit_price not in (Decimal("12.00"), Decimal("5.00"))
    assert error.overbilled == (changed.unit_price - before.unit_price) * before.quantity

    invoice, error = planted(ErrorType.QUANTITY_ABOVE_DELIVERY, seed)
    changed = invoice.lines[error.line_no - 1]
    delivered = DELIVERIES[0].lines[error.line_no - 1].quantity
    assert changed.quantity > delivered
    assert error.overbilled == (changed.quantity - delivered) * changed.unit_price

    invoice, error = planted(ErrorType.UNAUTHORISED_FEE, seed)
    fee = invoice.lines[error.line_no - 1]
    allowed = Decimal("40.00") if fee.description == "Freight" else Decimal(0)
    assert error.overbilled == fee.amount - allowed
    assert invoice.subtotal - CORRECT.subtotal == error.overbilled

    invoice, error = planted(ErrorType.ARITHMETIC_ERROR, seed)
    if error.line_no:
        stated = invoice.lines[error.line_no - 1]
        assert stated.amount - stated.quantity * stated.unit_price == error.overbilled
    else:
        assert invoice.subtotal - sum(x.amount for x in invoice.lines) == error.overbilled

    # The ledger invoice sent again: its whole 120.00 is overbilled.
    invoice, error = planted(ErrorType.DUPLICATE_INVOICE, seed)
    assert (invoice.invoice_number, invoice.po_reference) == ("S-0007", "PO-0")
    assert (error.line_no, error.overbilled) == (None, Decimal("120.00"))


def test_overcharge_past_a_threshold_leaves_the_other_lines_alone():
    # 90 widgets at 10.00 are 900.00 of goods: under the 1,000.00 discount threshold.
    invoice = with_lines(
        EMPTY,
        [line("goods", "W", "Widget", 90, "10.00"), line("fee", None, "Freight", 1, "40.00")],
    )
    rules = [r for r in RULES if not isinstance(r, Surcharge)]
    result = plant(
        invoice, ErrorType.EXPIRED_RATE, rules, CLAUSES, ORDER, DELIVERIES, [], Random(0)
    )
    assert result is not None
    after, error = result
    # At the old 12.00 the goods come to 1,080.00, but no discount is owed on 900.00.
    assert after.lines[1:] == invoice.lines[1:]
    assert error.overbilled == after.subtotal - invoice.subtotal == Decimal("180.00")


def test_plant_leaves_invoices_with_a_percentage_surcharge_alone():
    # 2% of 500.00: overstating the goods would take the surcharge with them.
    invoice = with_lines(
        EMPTY,
        [
            line("goods", "W", "Widget", 50, "10.00"),
            line("fee", None, "Fuel surcharge", 1, "10.00"),
        ],
    )
    for error in (ErrorType.EXPIRED_RATE, ErrorType.WRONG_UNIT_PRICE):
        assert plant(invoice, error, RULES, CLAUSES, ORDER, DELIVERIES, [], Random(0)) is None


def test_plant_declines_when_the_terms_offer_no_way():
    plain = [r for r in RULES if isinstance(r, FixedPrice) and r.clause_id == "C#1"]
    invoice = with_lines(EMPTY, [line("goods", "W", "Widget", 50, "12.00")])
    for error in (
        ErrorType.EXPIRED_RATE,
        ErrorType.MISSED_VOLUME_TIER,
        ErrorType.OVER_CAP,
        ErrorType.MISSED_DISCOUNT,
        ErrorType.UNAUTHORISED_FEE,
    ):
        assert plant(invoice, error, plain, CLAUSES, ORDER, DELIVERIES, [], Random(0)) is None
