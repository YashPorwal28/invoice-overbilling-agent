import random
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from overbilling.engine import (
    CaseFile,
    assess,
    decide,
    fee_key,
    is_freight,
    quote_is_verbatim,
)
from overbilling.models import (
    AmbiguousTerm,
    Assessment,
    Cap,
    Clause,
    Decision,
    Delivery,
    DeliveryLine,
    Discount,
    ErrorType,
    FeeExclusion,
    FixedPrice,
    Freight,
    Invoice,
    InvoiceLine,
    LineKind,
    PastInvoice,
    PurchaseOrder,
    PurchaseOrderLine,
    Rule,
    Surcharge,
    Tier,
    VolumeTier,
)

D = Decimal
ON = date(2026, 6, 15)


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), ROUND_HALF_UP)


class Contract:
    def __init__(self) -> None:
        self.rules: list[Rule] = []
        self.clauses: dict[str, Clause] = {}

    def add(
        self,
        cls: Any,
        amendment: int = 0,
        start: date = date(2026, 1, 1),
        end: date | None = None,
        contract_id: str = "CON-1",
        supplier_id: str = "SUP-1",
        **fields: Any,
    ) -> str:
        clause_id = f"CON-1-A{amendment}#{len(self.clauses) + 1}"
        quote = f"Term {len(self.clauses) + 1} applies to this order"
        self.clauses[clause_id] = Clause(
            id=clause_id,
            document_id=f"CON-1-A{amendment}",
            contract_id=contract_id,
            supplier_id=supplier_id,
            document_kind="amendment" if amendment else "base",
            amendment_no=amendment,
            section=str(len(self.clauses) + 1),
            heading="Pricing",
            text=f"Pricing.  {quote}.",
            effective_from=start,
            effective_to=end,
        )
        self.rules.append(cls(clause_id=clause_id, quote=quote, **fields))
        return clause_id

    def price(self, sku: str, unit_price: str, **kw: Any) -> str:
        return self.add(FixedPrice, sku=sku, unit_price=D(unit_price), **kw)

    def tiers(self, sku: str, *steps: tuple[str, str], **kw: Any) -> str:
        tiers = [Tier(min_quantity=D(q), unit_price=D(p)) for q, p in steps]
        return self.add(VolumeTier, sku=sku, tiers=tiers, **kw)


def goods(sku: str | None, qty: str, price: str, amount: str | None = None) -> InvoiceLine:
    return InvoiceLine(
        line_no=0,
        kind=LineKind.GOODS,
        sku=sku,
        description=f"Item {sku}",
        quantity=D(qty),
        unit_price=D(price),
        amount=D(amount) if amount else cents(D(qty) * D(price)),
    )


def fee(description: str, amount: str) -> InvoiceLine:
    return InvoiceLine(
        line_no=0,
        kind=LineKind.FEE,
        description=description,
        quantity=D(1),
        unit_price=D(amount),
        amount=D(amount),
    )


def discount(amount: str) -> InvoiceLine:
    return fee("Contract discount", f"-{amount}").model_copy(update={"kind": LineKind.DISCOUNT})


def invoice(*lines: InvoiceLine, **kw: Any) -> Invoice:
    numbered = [line.model_copy(update={"line_no": n}) for n, line in enumerate(lines, 1)]
    subtotal = sum((line.amount for line in numbered), D(0))
    fields: dict[str, Any] = {
        "invoice_number": "INV-9",
        "supplier_name": "Acme",
        "invoice_date": ON,
        "po_reference": "PO-1",
        "lines": numbered,
        "subtotal": subtotal,
        "tax": D(0),
    }
    fields.update(kw)
    fields.setdefault("total", fields["subtotal"] + fields["tax"])
    return Invoice(**fields)


ORDER = PurchaseOrder(
    id="PO-1",
    supplier_id="SUP-1",
    contract_id="CON-1",
    order_date=date(2026, 6, 1),
    lines=[
        PurchaseOrderLine(
            line_no=n, sku=sku, description=f"Item {sku}", quantity=D(1), unit_price=D(1)
        )
        for n, sku in enumerate(("A", "B", "H", "S0", "S1", "S2", "S3", "S4"), 1)
    ],
)


def delivery(number: int = 1, **quantities: str) -> Delivery:
    return Delivery(
        id=f"DEL-{number}",
        purchase_order_id="PO-1",
        delivered_on=date(2026, 6, 10),
        lines=[DeliveryLine(sku=sku, quantity=D(q)) for sku, q in quantities.items()],
    )


def past(bill: Invoice, number: str = "INV-1", po: str = "PO-1") -> PastInvoice:
    return PastInvoice(
        id=f"PAST-{number}",
        supplier_id="SUP-1",
        invoice_number=number,
        invoice_date=date(2026, 6, 2),
        purchase_order_id=po,
        total=bill.total,
        lines=bill.lines,
    )


def case(*deliveries: Delivery, past_invoices: list[PastInvoice] | None = None) -> CaseFile:
    return CaseFile(order=ORDER, deliveries=list(deliveries), past_invoices=past_invoices or [])


def check(contract: Contract, bill: Invoice, files: CaseFile) -> Assessment:
    result = assess(bill, contract.rules, contract.clauses, files)
    assert result.overbilled == result.billed - result.expected
    return result


def found(result: Assessment) -> list[tuple[ErrorType, int | None, Decimal]]:
    return [(f.error_type, f.line_no, f.overbilled) for f in result.findings]


def codes(result: Assessment) -> list[str]:
    return [q.code for q in result.open_questions]


def test_clean_invoice_is_approved() -> None:
    c = Contract()
    c.price("A", "11.40")
    result = check(c, invoice(goods("A", "500", "11.40")), case(delivery(A="500")))
    assert (result.billed, result.expected, result.findings) == (D("5700.00"), D("5700.00"), [])
    assert decide(result) is Decision.APPROVE


def test_wrong_unit_price_cites_the_clause_and_shows_the_sum() -> None:
    c = Contract()
    clause = c.price("A", "11.40")
    result = check(c, invoice(goods("A", "500", "11.90")), case(delivery(A="500")))
    assert found(result) == [(ErrorType.WRONG_UNIT_PRICE, 1, D("250.00"))]
    finding = result.findings[0]
    assert (finding.clause_id, finding.quote) == (clause, c.rules[0].quote)
    assert [(s.expression, s.result) for s in finding.calculation] == [
        ("500 x 11.90", D("5950.00")),
        ("500 x 11.40", D("5700.00")),
        ("5950.00 - 5700.00", D("250.00")),
    ]
    assert decide(result) is Decision.DISPUTE


@pytest.mark.parametrize(
    ("quantity", "allowed_price"), [("499", "10.00"), ("500", "9.00"), ("499.5", "10.00")]
)
def test_tier_threshold_is_reached_exactly(quantity: str, allowed_price: str) -> None:
    c = Contract()
    c.tiers("A", ("0", "10.00"), ("500", "9.00"))
    result = check(c, invoice(goods("A", quantity, "10.00")), case(delivery(A=quantity)))
    over = cents(D(quantity) * (D("10.00") - D(allowed_price)))
    expected = [(ErrorType.MISSED_VOLUME_TIER, 1, over)] if over else []
    assert found(result) == expected


def test_tier_is_chosen_by_delivered_quantity() -> None:
    c = Contract()
    c.tiers("A", ("0", "10.00"), ("500", "9.00"))
    result = check(c, invoice(goods("A", "500", "10.00")), case(delivery(A="400")))
    # 400 delivered never reaches the 500 tier, so only the 100 missing units are wrong
    assert found(result) == [(ErrorType.QUANTITY_ABOVE_DELIVERY, 1, D("1000.00"))]


def test_short_delivery_is_credited_at_the_invoiced_price_when_that_is_lower() -> None:
    c = Contract()
    c.price("A", "10.00")
    result = check(c, invoice(goods("A", "100", "8.00")), case(delivery(A="90")))
    assert found(result) == [(ErrorType.QUANTITY_ABOVE_DELIVERY, 1, D("80.00"))]


def test_price_and_quantity_on_one_line_add_up() -> None:
    c = Contract()
    c.price("A", "10.00")
    before = invoice(goods("A", "30", "10.00"))
    files = case(delivery(1, A="60"), delivery(2, A="40"), past_invoices=[past(before)])
    result = check(c, invoice(goods("A", "80", "10.50")), files)
    # 80 x 0.50 = 40; 100 delivered less 30 billed leaves 70, so 10 x 10.00
    assert found(result) == [
        (ErrorType.WRONG_UNIT_PRICE, 1, D("40.00")),
        (ErrorType.QUANTITY_ABOVE_DELIVERY, 1, D("100.00")),
    ]
    quantity = result.findings[1]
    assert quantity.clause_id is None
    assert quantity.record_ids == ["PO-1", "DEL-1", "DEL-2", "PAST-INV-1"]
    assert (quantity.calculation[0].expression, quantity.calculation[0].result) == (
        "100 - 30",
        D("70"),
    )
    assert result.expected == D("700.00")


def test_nothing_delivered_means_nothing_is_owed() -> None:
    c = Contract()
    c.tiers("A", ("0", "10.00"), ("500", "9.00"))
    result = check(c, invoice(goods("A", "500", "9.00")), case(delivery(B="1")))
    assert found(result) == [(ErrorType.QUANTITY_ABOVE_DELIVERY, 1, D("4500.00"))]
    assert result.expected == D("0.00")


def test_lines_of_one_sku_share_delivery_tier_and_cap() -> None:
    c = Contract()
    c.tiers("A", ("0", "10.00"), ("100", "9.00"))
    c.add(Cap, sku="A", max_amount=D("900"))
    bill = invoice(goods("A", "60", "9.00"), goods("A", "60", "9.00"))
    result = check(c, bill, case(delivery(A="110")))
    # 110 accepted: 60 + 50 at 9.00 = 990, of which the cap allows 900
    assert found(result) == [
        (ErrorType.QUANTITY_ABOVE_DELIVERY, 2, D("90.00")),
        (ErrorType.OVER_CAP, 2, D("90.00")),
    ]
    assert result.findings[1].calculation[0].expression == "900.00 - 540.00"
    assert result.expected == D("900.00")


def test_cap_takes_only_what_is_left_after_the_price_step() -> None:
    c = Contract()
    c.price("H", "80.00")
    cap = c.add(Cap, sku="H", max_amount=D("1000.00"))
    result = check(c, invoice(goods("H", "14.5", "90.00")), case(delivery(H="14.5")))
    assert found(result) == [
        (ErrorType.WRONG_UNIT_PRICE, 1, D("145.00")),
        (ErrorType.OVER_CAP, 1, D("160.00")),
    ]
    assert result.findings[1].clause_id == cap


def test_amounts_round_half_up_and_a_cent_is_tolerated() -> None:
    c = Contract()
    c.price("A", "1.0050")
    files = case(delivery(A="2.5"))
    # 2.5 x 1.005 = 2.5125, billed as 2.51
    assert check(c, invoice(goods("A", "2.5", "1.0050")), files).findings == []
    c2 = Contract()
    c2.price("A", "1.0050")
    one = case(delivery(A="1"))
    assert check(c2, invoice(goods("A", "1", "1.0050", "1.02")), one).findings == []
    over = check(c2, invoice(goods("A", "1", "1.0050", "1.03")), one)
    assert found(over) == [(ErrorType.ARITHMETIC_ERROR, 1, D("0.02"))]
    assert over.findings[0].calculation[0].result == D("1.01")


def test_understated_amount_is_netted_within_its_line_only() -> None:
    c = Contract()
    c.price("A", "9.00")
    bill = invoice(goods("A", "10", "10.00", "90.00"), goods("A", "1", "10.00"))
    result = check(c, bill, case(delivery(A="11")))
    assert found(result) == [(ErrorType.WRONG_UNIT_PRICE, 2, D("1.00"))]


def test_header_figures_that_do_not_add_up() -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(
        goods("A", "10", "10.00"),
        subtotal=D("110.00"),
        tax_rate_percent=D("10"),
        tax=D("12.00"),
        total=D("125.00"),
    )
    result = check(c, bill, case(delivery(A="10")))
    assert found(result) == [
        (ErrorType.ARITHMETIC_ERROR, None, D("10.00")),
        (ErrorType.ARITHMETIC_ERROR, None, D("1.00")),
        (ErrorType.ARITHMETIC_ERROR, None, D("3.00")),
    ]
    assert result.overbilled == D("14.00")
    low = invoice(goods("A", "10", "10.00"), total=D("90.00"))
    assert check(c, low, case(delivery(A="10"))).findings == []


@pytest.mark.parametrize(
    ("quantity", "given", "short"),
    [("99", "0", "0"), ("100", "0", "50.00"), ("100", "30.00", "20.00"), ("100", "50.00", "0")],
)
def test_discount_applies_from_the_threshold(quantity: str, given: str, short: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    clause = c.add(Discount, percent=D(5), min_goods_subtotal=D("1000"))
    lines = [goods("A", quantity, "10.00")]
    if D(given):
        lines.append(discount(given))
    result = check(c, invoice(*lines), case(delivery(A=quantity)))
    assert [f.overbilled for f in result.findings] == ([D(short)] if D(short) else [])
    assert result.overbilled == D(short)
    for f in result.findings:
        assert (f.error_type, f.line_no, f.clause_id) == (ErrorType.MISSED_DISCOUNT, None, clause)


@pytest.mark.parametrize(
    ("given", "shortfall", "overbilled"), [(None, "100.00", "200.00"), ("110.00", None, "90.00")]
)
def test_price_error_under_a_discount_is_netted_exactly(
    given: str | None, shortfall: str | None, overbilled: str
) -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(Discount, percent=D(10))
    lines = [goods("A", "100", "11.00")] + ([discount(given)] if given else [])
    result = check(c, invoice(*lines), case(delivery(A="100")))
    amounts = [D("100.00")] + ([D(shortfall)] if shortfall else [])
    assert [f.overbilled for f in result.findings] == amounts
    assert result.overbilled == D(overbilled)


def test_voluntary_discount_does_not_offset_an_overcharge() -> None:
    c = Contract()
    c.price("A", "10.00")
    result = check(c, invoice(goods("A", "10", "11.00"), discount("25.00")), case(delivery(A="10")))
    assert (result.billed, result.overbilled) == (D("85.00"), D("10.00"))


def test_superseded_price_is_an_expired_rate_until_the_amendment_starts() -> None:
    c = Contract()
    c.price("A", "12.00")
    c.price("A", "11.00", amendment=1, start=date(2026, 6, 15))
    files = case(delivery(A="10"))
    result = check(c, invoice(goods("A", "10", "12.00")), files)
    assert found(result) == [(ErrorType.EXPIRED_RATE, 1, D("10.00"))]
    day_before = invoice(goods("A", "10", "12.00"), invoice_date=date(2026, 6, 14))
    assert check(c, day_before, files).findings == []


@pytest.mark.parametrize(
    ("on", "over"),
    [
        (date(2026, 3, 1), "0"),
        (date(2026, 3, 31), "0"),
        (date(2026, 4, 1), "20.00"),
    ],
)
def test_temporary_amendment_lapses_back_to_the_base_price(on: date, over: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    c.price("A", "12.00", amendment=1, start=date(2026, 3, 1), end=date(2026, 3, 31))
    bill = invoice(goods("A", "10", "12.00"), invoice_date=on)
    result = check(c, bill, case(delivery(A="10")))
    assert result.overbilled == D(over)
    assert [f.error_type for f in result.findings] == ([ErrorType.EXPIRED_RATE] if D(over) else [])


def test_fixed_price_in_an_amendment_replaces_the_tiers() -> None:
    c = Contract()
    c.tiers("A", ("0", "10.00"), ("100", "9.00"))
    clause = c.price("A", "8.50", amendment=1)
    result = check(c, invoice(goods("A", "200", "9.00")), case(delivery(A="200")))
    assert found(result) == [(ErrorType.EXPIRED_RATE, 1, D("100.00"))]
    assert result.findings[0].clause_id == clause


def test_fees_are_limited_shared_and_excluded() -> None:
    c = Contract()
    c.price("A", "10.00")
    exclusion = c.add(FeeExclusion)
    fuel = c.add(Surcharge, name="Fuel Surcharge", max_percent_of_goods=D("2.5"))
    freight = c.add(Freight, max_amount=D("40"))
    bill = invoice(
        goods("A", "100", "10.00"),
        fee("fuel  surcharge", "20.00"),
        fee("Fuel surcharge", "10.00"),
        fee("Shipping charge", "55.00"),
        fee("Handling", "12.00"),
    )
    result = check(c, bill, case(delivery(A="100")))
    assert found(result) == [
        (ErrorType.UNAUTHORISED_FEE, 3, D("5.00")),
        (ErrorType.UNAUTHORISED_FEE, 4, D("15.00")),
        (ErrorType.UNAUTHORISED_FEE, 5, D("12.00")),
    ]
    assert [f.clause_id for f in result.findings] == [fuel, freight, exclusion]
    assert all(f.quote for f in result.findings)


@pytest.mark.parametrize(("quantity", "over"), [("49", "0"), ("50", "25.00")])
def test_freight_is_free_from_the_threshold(quantity: str, over: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(Freight, max_amount=D("25"), free_from_goods_subtotal=D("500"))
    bill = invoice(goods("A", quantity, "10.00"), fee("Delivery", "25.00"))
    assert check(c, bill, case(delivery(A=quantity))).overbilled == D(over)


def test_fee_with_no_clause_to_rely_on_is_a_question() -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(goods("A", "1", "10.00"), fee("Handling", "5.00"))
    result = check(c, bill, case(delivery(A="1")))
    assert (result.findings, codes(result)) == ([], ["no_price_term"])
    assert decide(result) is Decision.INSUFFICIENT_EVIDENCE


def test_ambiguous_price_still_allows_the_quantity_finding() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(AmbiguousTerm, amendment=1, affects="price", sku="A", reason="market rate")
    result = check(c, invoice(goods("A", "10", "12.00")), case(delivery(A="8")))
    assert found(result) == [(ErrorType.QUANTITY_ABOVE_DELIVERY, 1, D("24.00"))]
    assert codes(result) == ["ambiguous_term"]
    assert decide(result) is Decision.DISPUTE


def test_later_amendment_settles_an_ambiguous_term() -> None:
    c = Contract()
    c.add(AmbiguousTerm, affects="price", reason="market rate")
    c.price("A", "10.00", amendment=1)
    result = check(c, invoice(goods("A", "10", "10.00")), case(delivery(A="10")))
    assert decide(result) is Decision.APPROVE


def test_ambiguous_discount_cap_and_fee_terms() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(FeeExclusion)
    c.add(Surcharge, name="Fuel surcharge", max_amount=D("5"))
    for affects in ("discount", "cap", "surcharge", "freight"):
        c.add(AmbiguousTerm, affects=affects, reason="not a number")
    bill = invoice(
        goods("A", "10", "10.00"),
        fee("Fuel surcharge", "8.00"),
        fee("Handling", "5.00"),
        fee("Freight", "5.00"),
    )
    result = check(c, bill, case(delivery(A="10")))
    assert found(result) == [(ErrorType.UNAUTHORISED_FEE, 2, D("3.00"))]
    assert [(q.code, q.line_no) for q in result.open_questions] == [
        ("ambiguous_term", 1),
        ("ambiguous_term", 3),
        ("ambiguous_term", 4),
        ("ambiguous_term", None),
    ]


def test_two_prices_at_one_amendment_conflict() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.price("A", "10")
    files = case(delivery(A="1"))
    assert decide(check(c, invoice(goods("A", "1", "10.00")), files)) is Decision.APPROVE
    c.price("A", "11.00")
    result = check(c, invoice(goods("A", "1", "12.00")), files)
    assert (result.findings, codes(result)) == ([], ["conflicting_terms"])


def test_missing_records_and_terms_are_questions() -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(goods("A", "1", "10.00"), goods("B", "1", "10.00"))
    assert codes(check(c, bill, case())) == [
        "no_delivery_record",
        "no_delivery_record",
        "no_price_term",
    ]
    lapsed = Contract()
    lapsed.price("A", "10.00", end=date(2026, 5, 31))
    result = check(lapsed, invoice(goods("A", "1", "10.00")), case(delivery(A="1")))
    assert codes(result) == ["no_contract_in_force", "no_price_term"]
    orderless = CaseFile(order=None, deliveries=[], past_invoices=[])
    wrong_sum = invoice(goods("A", "2", "10.00", "25.00"))
    result = check(c, wrong_sum, orderless)
    assert found(result) == [(ErrorType.ARITHMETIC_ERROR, 1, D("5.00"))]
    assert codes(result) == ["purchase_order_not_found"]


@pytest.mark.parametrize("bad", ["quote", "clause_id", "contract", "supplier"])
def test_rules_that_cannot_be_traced_to_the_contract_are_not_used(bad: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    other: dict[str, Any] = {}
    if bad == "contract":
        other["contract_id"] = "CON-2"
    if bad == "supplier":
        other["supplier_id"] = "SUP-2"
    c.price("A", "5.00", amendment=1, **other)
    if bad == "quote":
        c.rules[1] = c.rules[1].model_copy(update={"quote": "Prices are five dollars"})
    if bad == "clause_id":
        c.rules[1] = c.rules[1].model_copy(update={"clause_id": "CON-1-A9#1"})
    result = check(c, invoice(goods("A", "1", "10.00")), case(delivery(A="1")))
    assert (result.findings, codes(result)) == ([], ["unverified_quote"])


def test_unverified_lapsed_rule_is_ignored_silently() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.price("A", "12.00", start=date(2025, 1, 1), end=date(2025, 12, 31))
    c.rules[1] = c.rules[1].model_copy(update={"quote": "Prices are twelve dollars"})
    result = check(c, invoice(goods("A", "1", "12.00")), case(delivery(A="1")))
    assert found(result) == [(ErrorType.WRONG_UNIT_PRICE, 1, D("2.00"))]
    assert codes(result) == []


def test_quote_is_whitespace_normalised_and_case_sensitive() -> None:
    assert quote_is_verbatim("10.00 per  unit", "The price is 10.00\nper unit.")
    assert not quote_is_verbatim("10.00 Per unit", "The price is 10.00 per unit.")
    assert not quote_is_verbatim("   ", "anything")


def test_resubmitted_invoice_number_is_a_duplicate() -> None:
    bill = invoice(goods("A", "10", "99.00"), invoice_number="inv 0042")
    earlier = past(bill, number="INV-0042", po="PO-0")
    result = check(Contract(), bill, case(past_invoices=[earlier]))
    assert found(result) == [(ErrorType.DUPLICATE_INVOICE, None, D("990.00"))]
    assert (result.expected, result.open_questions) == (D(0), [])
    assert result.findings[0].record_ids == ["PAST-INV-0042", "PO-1"]


@pytest.mark.parametrize(("delivered", "duplicate"), [("10", True), ("20", False)])
def test_same_lines_twice_is_a_duplicate_unless_both_were_delivered(
    delivered: str, duplicate: bool
) -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(goods("A", "10", "10.00"))
    result = check(c, bill, case(delivery(A=delivered), past_invoices=[past(bill)]))
    assert [f.error_type for f in result.findings] == (
        [ErrorType.DUPLICATE_INVOICE] if duplicate else []
    )


def test_findings_reconcile_with_billed_minus_expected_on_random_invoices() -> None:
    rng = random.Random(7)
    for _ in range(300):
        c = Contract()
        percent = D(rng.choice([2, 5, 10]))
        c.add(Discount, percent=percent, min_goods_subtotal=D("500"))
        lines, delivered, allowed = [], {}, []
        for index in range(rng.randint(1, 5)):
            sku = f"S{index}"
            price = D(rng.randint(100, 3000)) / 100
            billed_price = price + rng.choice([D(-1), D(0), D(0), D("0.05"), D("1.35")])
            billed_price = max(billed_price, D("0.50"))
            quantity = rng.randint(1, 80)
            received = rng.choice([quantity, quantity, rng.randint(0, quantity)])
            cap = D(rng.randint(100, 2000))
            c.price(sku, str(price))
            c.add(Cap, sku=sku, max_amount=cap)
            lines.append(goods(sku, str(quantity), str(billed_price)))
            delivered[sku] = str(received)
            allowed.append(min(received * min(price, billed_price), cap))
        billed_goods = sum((line.amount for line in lines), D(0))
        expected_goods = sum(allowed, D(0))
        on_billed = cents(billed_goods * percent / 100)
        on_expected = cents(expected_goods * percent / 100)
        given = rng.choice([D(0), on_billed]) if billed_goods >= 500 else D(0)
        if given:
            lines.append(discount(str(given)))
        result = check(c, invoice(*lines), case(delivery(1, **delivered)))

        due = on_expected if expected_goods >= 500 else D(0)
        short = due - given if due - given > D("0.01") else D(0)
        allowed_discount = due
        if not short:
            allowed_discount = max(min(due, given), given - (on_billed - on_expected))
        on_lines = sum((f.overbilled for f in result.findings if f.line_no), D(0))
        assert on_lines == billed_goods - expected_goods
        assert result.overbilled == billed_goods - given - (expected_goods - allowed_discount)
        assert result.overbilled >= 0
        if short:
            assert result.overbilled == on_lines + short


@pytest.mark.parametrize(
    ("contract_price", "billed_price", "quantity", "expected"),
    [
        # 990 is owed, short of the 1000 threshold
        ("9.90", "10.10", "100", [(ErrorType.WRONG_UNIT_PRICE, 1, D("20.00"))]),
        (
            "10.00",
            "11.00",
            "200",
            [
                (ErrorType.WRONG_UNIT_PRICE, 1, D("200.00")),
                (ErrorType.MISSED_DISCOUNT, None, D("100.00")),
            ],
        ),
    ],
)
def test_discount_is_judged_on_the_goods_actually_owed(
    contract_price: str,
    billed_price: str,
    quantity: str,
    expected: list[tuple[ErrorType, int | None, Decimal]],
) -> None:
    c = Contract()
    c.price("A", contract_price)
    c.add(Discount, percent=D(5), min_goods_subtotal=D("1000"))
    bill = invoice(goods("A", quantity, billed_price))
    result = check(c, bill, case(delivery(A=quantity)))
    assert found(result) == expected
    assert result.overbilled == sum(f.overbilled for f in result.findings)


def test_free_freight_is_judged_on_the_goods_actually_owed() -> None:
    c = Contract()
    c.price("A", "9.90")
    c.add(Freight, max_amount=D("40"), free_from_goods_subtotal=D("1000"))
    bill = invoice(goods("A", "100", "10.10"), fee("Freight", "40.00"))
    assert check(c, bill, case(delivery(A="100"))).overbilled == D("20.00")


def test_percentage_fee_is_limited_by_the_goods_actually_owed() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(Surcharge, name="Fuel surcharge", max_percent_of_goods=D(10))
    bill = invoice(goods("A", "100", "11.00"), fee("Fuel surcharge", "110.00"))
    result = check(c, bill, case(delivery(A="100")))
    assert [f.overbilled for f in result.findings] == [D("100.00"), D("10.00")]
    assert result.overbilled == D("110.00")


def test_a_fee_that_only_mentions_delivery_is_not_freight() -> None:
    c = Contract()
    c.price("A", "10.00")
    c.add(FeeExclusion)
    c.add(Freight, max_amount=D("40"))
    c.add(Surcharge, name="Delivery fuel surcharge", max_amount=D("30"))
    bill = invoice(
        goods("A", "1", "10.00"),
        fee("Delivery insurance", "40.00"),
        fee("Delivery administration fee", "40.00"),
        fee("Pallet handling and delivery", "40.00"),
        fee("Delivery fuel surcharge", "25.00"),
        fee("Standard delivery to site", "40.00"),
    )
    result = check(c, bill, case(delivery(A="1")))
    assert [(f.line_no, f.overbilled) for f in result.findings] == [
        (2, D("40.00")),
        (3, D("40.00")),
        (4, D("40.00")),
    ]


@pytest.mark.parametrize(
    ("description", "over"),
    [
        ("Fuel surcharge (3%)", "3.00"),
        ("Fuel charge", "3.00"),
        ("Levy of the fuel at 2.5%", "3.00"),
        ("Fuel surcharge administration", "8.00"),
    ],
)
def test_surcharge_names_match_on_their_distinctive_words(description: str, over: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    exclusion = c.add(FeeExclusion)
    fuel = c.add(Surcharge, name="fuel surcharge", max_amount=D("5"))
    bill = invoice(goods("A", "1", "10.00"), fee(description, "8.00"))
    result = check(c, bill, case(delivery(A="1")))
    assert [(f.overbilled, f.clause_id) for f in result.findings] == [
        (D(over), fuel if over == "3.00" else exclusion)
    ]


def test_without_delivery_records_a_renumbered_repeat_is_only_a_question() -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(goods("A", "10", "10.00"))
    result = check(c, bill, case(past_invoices=[past(bill)]))
    assert (result.findings, codes(result)) == ([], ["no_delivery_record"])


@pytest.mark.parametrize(("quantity", "over"), [("12", "0"), ("13", "10.00")])
def test_credit_line_frees_delivered_quantity(quantity: str, over: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(goods("A", quantity, "10.00"), goods("A", "-2", "10.00"))
    assert check(c, bill, case(delivery(A="10"))).overbilled == D(over)


@pytest.mark.parametrize("tax", ["10.00", "9.00"])
def test_understated_subtotal_with_a_correct_total_is_not_a_finding(tax: str) -> None:
    c = Contract()
    c.price("A", "10.00")
    bill = invoice(
        goods("A", "10", "10.00"),
        subtotal=D("90.00"),
        tax_rate_percent=D(10),
        tax=D(tax),
        total=D("110.00"),
    )
    assert check(c, bill, case(delivery(A="10"))).findings == []


@pytest.mark.parametrize(
    "wording", ["Return credit", "Credit for damaged goods", "Goodwill credit"]
)
def test_a_credit_does_not_stand_in_for_the_contract_discount(wording: str) -> None:
    contract = Contract()
    contract.price("A", "10.00")
    contract.add(Discount, percent=D("5"), min_goods_subtotal=D("1000"))
    credit = discount("60.00").model_copy(update={"description": wording})
    result = check(contract, invoice(goods("A", "120", "10.00"), credit), case(delivery(A="120")))
    assert found(result) == [(ErrorType.MISSED_DISCOUNT, None, D("60.00"))]


@pytest.mark.parametrize("wording", ["Volume rebate", "Settlement allowance", "Less 5%"])
def test_a_deduction_worded_as_a_discount_counts(wording: str) -> None:
    contract = Contract()
    contract.price("A", "10.00")
    contract.add(Discount, percent=D("5"), min_goods_subtotal=D("1000"))
    given = discount("60.00").model_copy(update={"description": wording})
    result = check(contract, invoice(goods("A", "120", "10.00"), given), case(delivery(A="120")))
    assert found(result) == []


@pytest.mark.parametrize(
    "description",
    [
        "Haulage",
        "Transport charge",
        "Postage",
        "Carriage and packing",
        "Shipping & handling",
        "Courier fee",
        "Express delivery",
        "Freight PO-4471",
    ],
)
def test_other_names_for_freight_are_held_to_the_freight_limit(description: str) -> None:
    assert is_freight(description)


@pytest.mark.parametrize(
    "description",
    ["Delivery insurance", "Delivery administration fee", "Pallet handling and delivery"],
)
def test_a_fee_that_is_more_than_freight_is_not_freight(description: str) -> None:
    assert not is_freight(description)


def test_months_years_and_references_do_not_change_which_fee_it_is() -> None:
    assert fee_key("Fuel surcharge March 2026") == fee_key("Fuel charge")
    assert fee_key("Fuel surcharge PO-4471") == fee_key("Fuel surcharge")


def test_questions_about_terms_read_as_sentences() -> None:
    c = Contract()
    c.add(AmbiguousTerm, affects="price", sku="A", reason="No unit price is stated.")
    c.price("B", "10.00")
    c.price("B", "11.00")
    bill = invoice(goods("A", "1", "10.00"), goods("B", "1", "10.00"))
    result = check(c, bill, case(delivery(A="1", B="1")))

    assert [q.detail for q in result.open_questions] == [
        "The price term for A is ambiguous: no unit price is stated.",
        "Clauses of equal rank give different values for the price term for B.",
    ]


def test_an_item_the_order_does_not_list_is_a_question_not_an_undelivered_quantity() -> None:
    c = Contract()
    c.price("C", "10.00")
    result = check(c, invoice(goods("C", "5", "12.00", "70.00")), case(delivery(A="5")))

    assert found(result) == [
        (ErrorType.ARITHMETIC_ERROR, 1, D("10.00")),
        (ErrorType.WRONG_UNIT_PRICE, 1, D("10.00")),
    ]
    assert codes(result) == ["item_not_on_order"]
