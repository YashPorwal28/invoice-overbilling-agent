"""Works out what a supplier invoice should have charged. Pure functions, no I/O."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from overbilling.models import (
    AmbiguousTerm,
    Assessment,
    CalculationStep,
    Cap,
    Clause,
    Decision,
    Delivery,
    Discount,
    ErrorType,
    FeeExclusion,
    Finding,
    FixedPrice,
    Freight,
    Invoice,
    InvoiceLine,
    LineKind,
    OpenQuestion,
    PastInvoice,
    PurchaseOrder,
    Rule,
    Surcharge,
    VolumeTier,
)

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
# The words that make a fee freight, shared with the invoice and clause readers.
FREIGHT_WORDS = {
    "freight",
    "shipping",
    "delivery",
    "carriage",
    "haulage",
    "transport",
    "transportation",
    "postage",
    "courier",
}
# A description made of anything else as well is some other fee.
FREIGHT_FILLERS = {
    "charge",
    "charges",
    "fee",
    "cost",
    "costs",
    "to",
    "site",
    "standard",
    "express",
    "and",
    "packing",
    "handling",
}
# dates and references that follow a fee's name without changing which fee it is
MONTHS = {
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "jan",
    "feb",
    "mar",
    "apr",
    "jun",
    "jul",
    "aug",
    "sep",
    "sept",
    "oct",
    "nov",
    "dec",
}
REFERENCE_WORDS = {"po", "ref", "order", "no", "number", "for"}
GENERIC_FEE_WORDS = {"fee", "charge", "charges", "surcharge", "levy", "at", "of", "the"}
DISCOUNT_WORDING = re.compile(r"discount|rebate|allowance|\d ?%|per ?cent", re.IGNORECASE)


@dataclass(frozen=True)
class CaseFile:
    """Everything one invoice is checked against. past_invoices are the same supplier's."""

    order: PurchaseOrder | None
    deliveries: list[Delivery]
    past_invoices: list[PastInvoice]


def quote_is_verbatim(quote: str, clause_text: str) -> bool:
    words = " ".join(quote.split())
    return bool(words) and words in " ".join(clause_text.split())


def decide(assessment: Assessment) -> Decision:
    if assessment.findings:
        return Decision.DISPUTE
    if assessment.open_questions:
        return Decision.INSUFFICIENT_EVIDENCE
    return Decision.APPROVE


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def normalise_name(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", name.lower()))


def _naming_words(description: str) -> set[str]:
    words = {w for w in normalise_name(description).split() if not any(c.isdigit() for c in w)}
    return words - MONTHS - REFERENCE_WORDS


def fee_key(name: str) -> str:
    """What tells one fee from another, so "Fuel charge" and "Fuel surcharge (3%)" match."""
    words = _naming_words(name) - GENERIC_FEE_WORDS
    return " ".join(sorted(words)) or normalise_name(name)


def is_freight(description: str) -> bool:
    words = _naming_words(description)
    return bool(words & FREIGHT_WORDS) and words <= FREIGHT_WORDS | FREIGHT_FILLERS


def slot(rule: Rule) -> tuple[str, str | None]:
    """The term a rule sets. An ambiguous rule with no SKU touches every SKU."""
    match rule:
        case FixedPrice() | VolumeTier():
            return "price", rule.sku
        case Cap():
            return "cap", rule.sku
        case Surcharge():
            return "surcharge", fee_key(rule.name)
        case AmbiguousTerm():
            return rule.affects, rule.sku
        case _:
            return rule.kind, None


def _in_force(clause: Clause, on: date) -> bool:
    return clause.effective_from <= on and (
        clause.effective_to is None or on <= clause.effective_to
    )


def _value(rule: Rule) -> dict[str, Any]:
    return rule.model_dump(exclude={"clause_id", "quote", "name"})


def _continuing(reason: str) -> str:
    """Lower-cases an opening word, leaving codes and initials alone."""
    return reason[0].lower() + reason[1:] if reason[1:2].islower() else reason


class _Terms:
    """The rules that can be traced to the order's contract, seen from the invoice date."""

    def __init__(
        self,
        rules: list[Rule],
        clauses: dict[str, Clause],
        order: PurchaseOrder,
        on: date,
        questions: list[OpenQuestion],
    ) -> None:
        self.clauses = clauses
        self.on = on
        self.questions = questions
        self.rules: list[Rule] = []
        for rule in rules:
            clause = clauses.get(rule.clause_id)
            if clause is None:
                problem = "cites a clause that was not found"
            elif (clause.contract_id, clause.supplier_id) != (order.contract_id, order.supplier_id):
                problem = "cites a clause from another contract"
            elif not quote_is_verbatim(rule.quote, clause.text):
                problem = "quotes words that are not in the clause"
            else:
                self.rules.append(rule)
                continue
            if clause is None or _in_force(clause, on):
                question = OpenQuestion(
                    code="unverified_quote",
                    clause_id=rule.clause_id,
                    detail=f"A {rule.kind} term {problem} ({rule.clause_id}).",
                )
                if question not in questions:
                    questions.append(question)

    def amendment(self, rule: Rule) -> int:
        return self.clauses[rule.clause_id].amendment_no

    def current(self, rule: Rule) -> bool:
        return _in_force(self.clauses[rule.clause_id], self.on)

    def find(self, kind: str, key: str | None, line_no: int | None) -> tuple[Rule | None, bool]:
        """The winning rule for a slot, and whether an open question blocks the slot."""
        clear: list[Rule] = []
        vague: list[AmbiguousTerm] = []
        for rule in filter(self.current, self.rules):
            rule_kind, rule_key = slot(rule)
            if rule_kind != kind:
                continue
            if isinstance(rule, AmbiguousTerm):
                # surcharge ambiguities carry no fee name, so they can touch any of them
                if kind == "surcharge" or rule_key in (None, key):
                    vague.append(rule)
            elif rule_key == key:
                clear.append(rule)

        top = max(map(self.amendment, clear), default=-1)
        winners = [rule for rule in clear if self.amendment(rule) == top]
        # An unnamed surcharge ambiguity does not unsettle a fee its own document spells out.
        floor = top + 1 if kind == "surcharge" and winners else top
        label = f"{kind} term" if key is None else f"{kind} term for {key}"
        for rule in vague:
            if self.amendment(rule) >= floor:
                self.questions.append(
                    OpenQuestion(
                        code="ambiguous_term",
                        line_no=line_no,
                        clause_id=rule.clause_id,
                        detail=f"The {label} is ambiguous: {_continuing(rule.reason)}",
                    )
                )
                return None, True
        if any(_value(rule) != _value(winners[0]) for rule in winners):
            self.questions.append(
                OpenQuestion(
                    code="conflicting_terms",
                    line_no=line_no,
                    clause_id=winners[0].clause_id,
                    detail=f"Clauses of equal rank give different values for the {label}.",
                )
            )
            return None, True
        return (winners[0] if winners else None), False

    def names_surcharge(self, key: str) -> bool:
        return any(
            isinstance(rule, Surcharge) and self.current(rule) and slot(rule)[1] == key
            for rule in self.rules
        )

    def old_prices(self, sku: str, winner: Rule) -> set[Decimal]:
        """Prices for a SKU from lapsed or superseded rules."""
        prices: set[Decimal] = set()
        for rule in self.rules:
            if not isinstance(rule, FixedPrice | VolumeTier) or rule.sku != sku:
                continue
            clause = self.clauses[rule.clause_id]
            lapsed = clause.effective_to is not None and clause.effective_to < self.on
            superseded = self.current(rule) and clause.amendment_no < self.amendment(winner)
            if lapsed or superseded:
                if isinstance(rule, FixedPrice):
                    prices.add(rule.unit_price)
                else:
                    prices.update(tier.unit_price for tier in rule.tiers)
        return prices


def _price_at(rule: FixedPrice | VolumeTier, quantity: Decimal) -> Decimal:
    if isinstance(rule, FixedPrice):
        return rule.unit_price
    reached = [tier for tier in rule.tiers if tier.min_quantity <= quantity]
    return (reached[-1] if reached else rule.tiers[0]).unit_price


def _price_error(
    terms: _Terms, rule: Rule, sku: str, billed: Decimal, quantity: Decimal
) -> ErrorType:
    if billed in terms.old_prices(sku, rule):
        return ErrorType.EXPIRED_RATE
    if isinstance(rule, VolumeTier):
        allowed = _price_at(rule, quantity)
        floors = {tier.unit_price: tier.min_quantity for tier in rule.tiers}
        if billed in floors and floors[billed] < floors[allowed]:
            return ErrorType.MISSED_VOLUME_TIER
    return ErrorType.WRONG_UNIT_PRICE


def _step(label: str, expression: str, result: Decimal) -> CalculationStep:
    return CalculationStep(label=label, expression=expression, result=result)


def _remaining(label: str, start: Decimal, used: list[Decimal]) -> CalculationStep:
    """What is left of an allowance, never below zero."""
    left = start - sum(used, Decimal(0))
    # credit lines give quantity back
    parts = str(start) + "".join(f" {'-' if x > 0 else '+'} {abs(x)}" for x in used if x)
    if left < 0:
        return _step(f"{label}, nothing remains", parts, Decimal(0))
    return _step(label, parts, left)


class _Line:
    """One invoice line, brought down from the amount billed to the amount owed."""

    def __init__(self, line: InvoiceLine, findings: list[Finding]) -> None:
        self.line = line
        self.findings = findings
        self.owed = line.amount
        self.computed = money(line.quantity * line.unit_price)
        self.reduce(
            ErrorType.ARITHMETIC_ERROR,
            self.computed,
            [self.product(line.quantity, line.unit_price, "Quantity x unit price")],
            f"Line {line.line_no} states {line.amount}, but {line.quantity} x {line.unit_price} "
            f"is {self.computed}.",
        )

    @staticmethod
    def product(quantity: Decimal, price: Decimal, label: str) -> CalculationStep:
        return _step(label, f"{quantity} x {price}", money(quantity * price))

    def reduce(
        self,
        error_type: ErrorType,
        target: Decimal,
        steps: list[CalculationStep],
        explanation: str,
        rule: Rule | None = None,
        record_ids: list[str] | None = None,
    ) -> None:
        excess = self.owed - target
        if excess <= CENT:
            return
        self.findings.append(
            Finding(
                error_type=error_type,
                line_no=self.line.line_no,
                billed=self.owed,
                expected=target,
                overbilled=excess,
                clause_id=rule.clause_id if rule else None,
                quote=rule.quote if rule else None,
                record_ids=record_ids or [],
                calculation=[*steps, _step("Overbilled", f"{self.owed} - {target}", excess)],
                explanation=explanation,
            )
        )
        self.owed = target


def _check_goods(
    lines: list[InvoiceLine],
    terms: _Terms,
    case: CaseFile,
    order: PurchaseOrder,
    findings: list[Finding],
    questions: list[OpenQuestion],
) -> Decimal:
    deliveries = [d for d in case.deliveries if d.purchase_order_id == order.id]
    earlier = [p for p in case.past_invoices if p.purchase_order_id == order.id]
    billed_quantity: defaultdict[str | None, Decimal] = defaultdict(Decimal)
    for line in lines:
        billed_quantity[line.sku] += line.quantity
    taken: defaultdict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        if line.sku and line.quantity < 0:
            taken[line.sku] += line.quantity
    charged: defaultdict[str, Decimal] = defaultdict(Decimal)
    listed = {line.sku for line in order.lines}
    owed = ZERO

    for line in lines:
        checked = _Line(line, findings)
        sku = line.sku
        if sku is None:
            questions.append(
                OpenQuestion(
                    code="no_price_term",
                    line_no=line.line_no,
                    detail=f"Line {line.line_no} has no SKU to price or match to a delivery.",
                )
            )
            owed += checked.owed
            continue

        received = [x.quantity for d in deliveries for x in d.lines if x.sku == sku]
        before = [x.quantity for p in earlier for x in p.lines if x.sku == sku]
        delivered, billed_before = sum(received, Decimal(0)), sum(before, Decimal(0))
        available = max(delivered - billed_before, Decimal(0))
        tier_quantity, accepted = billed_quantity[sku], line.quantity
        if sku not in listed:
            # more likely the wrong order number than goods that never arrived
            questions.append(
                OpenQuestion(
                    code="item_not_on_order",
                    line_no=line.line_no,
                    detail=f"{sku} is not on purchase order {order.id}.",
                )
            )
        elif deliveries:
            tier_quantity = min(tier_quantity, available)
            if line.quantity > 0:
                accepted = max(min(line.quantity, available - taken[sku]), Decimal(0))
        else:
            questions.append(
                OpenQuestion(
                    code="no_delivery_record",
                    line_no=line.line_no,
                    detail=f"No delivery is recorded for purchase order {order.id}.",
                )
            )

        # A price below the contract's stands; undelivered units are credited at it.
        unit_price = line.unit_price
        rule, blocked = terms.find("price", sku, line.line_no)
        if isinstance(rule, FixedPrice | VolumeTier):
            contract_price = _price_at(rule, tier_quantity)
            unit_price = min(line.unit_price, contract_price)
            if line.unit_price > contract_price:
                target = money(line.quantity * contract_price)
                checked.reduce(
                    _price_error(terms, rule, sku, line.unit_price, tier_quantity),
                    target,
                    [
                        checked.product(line.quantity, line.unit_price, "Charged"),
                        checked.product(line.quantity, contract_price, "At the contract price"),
                    ],
                    f"{sku} is billed at {line.unit_price}; the contract price for "
                    f"{tier_quantity} units is {contract_price}.",
                    rule,
                )
        elif not blocked:
            questions.append(
                OpenQuestion(
                    code="no_price_term",
                    line_no=line.line_no,
                    detail=f"No price term in force covers {sku}.",
                )
            )

        target = money(accepted * unit_price)
        records = [order.id]
        records += [d.id for d in deliveries if any(x.sku == sku for x in d.lines)]
        records += [p.id for p in earlier if any(x.sku == sku for x in p.lines)]
        checked.reduce(
            ErrorType.QUANTITY_ABOVE_DELIVERY,
            target,
            [
                _remaining(
                    "Delivered, less billed already", delivered, [billed_before, taken[sku]]
                ),
                checked.product(line.quantity, unit_price, "Billed quantity"),
                checked.product(accepted, unit_price, "Accepted quantity"),
            ],
            f"{line.quantity} units of {sku} are billed but {accepted} are delivered and unbilled.",
            record_ids=records,
        )
        if line.quantity > 0:
            taken[sku] += accepted

        cap, _ = terms.find("cap", sku, line.line_no)
        if isinstance(cap, Cap):
            left = money(max(cap.max_amount - charged[sku], Decimal(0)))
            checked.reduce(
                ErrorType.OVER_CAP,
                min(target, left),
                [
                    _remaining(
                        "Cap, less charged on earlier lines"
                        if charged[sku]
                        else "Most the contract allows",
                        money(cap.max_amount),
                        [charged[sku]],
                    )
                ],
                f"{sku} is capped at {cap.max_amount} per invoice.",
                cap,
            )
        charged[sku] += checked.owed
        owed += checked.owed
    return owed


def _check_fees(
    fees: list[InvoiceLine],
    terms: _Terms,
    goods_owed: Decimal,
    findings: list[Finding],
    questions: list[OpenQuestion],
) -> Decimal:
    used: defaultdict[str, Decimal] = defaultdict(Decimal)
    owed = ZERO
    for line in fees:
        checked = _Line(line, findings)
        name = fee_key(line.description)
        kind: str = "surcharge"
        key: str | None = name
        if not terms.names_surcharge(name) and is_freight(line.description):
            kind, key, name = "freight", None, "freight"
        rule, blocked = terms.find(kind, key, line.line_no)
        if blocked:
            owed += checked.owed
            continue

        limit = ZERO
        steps: list[CalculationStep] = []
        if isinstance(rule, Freight):
            free_from = rule.free_from_goods_subtotal
            if free_from is not None and goods_owed >= free_from:
                steps.append(_step(f"Free from {free_from} of goods", "0", ZERO))
            else:
                limit = money(rule.max_amount)
                steps.append(_step("Freight limit", f"{rule.max_amount}", limit))
        elif isinstance(rule, Surcharge):
            if rule.max_percent_of_goods is None:
                assert rule.max_amount is not None
                limit = money(rule.max_amount)
                steps.append(_step("Fee limit", f"{rule.max_amount}", limit))
            else:
                limit = money(goods_owed * rule.max_percent_of_goods / 100)
                expression = f"{goods_owed} x {rule.max_percent_of_goods} / 100"
                steps.append(_step("Fee limit", expression, limit))
        else:
            rule, _ = terms.find("fee_exclusion", None, line.line_no)
            if not isinstance(rule, FeeExclusion):
                questions.append(
                    OpenQuestion(
                        code="no_price_term",
                        line_no=line.line_no,
                        detail=f"No term in force allows or forbids the fee '{line.description}'.",
                    )
                )
                owed += checked.owed
                continue

        left = max(limit - used[name], ZERO)
        if used[name]:
            steps.append(_remaining("Left of the limit", limit, [used[name]]))
        explanation = (
            f"The contract does not provide for the fee '{line.description}'."
            if isinstance(rule, FeeExclusion)
            else f"'{line.description}' is above what the contract allows."
        )
        checked.reduce(
            ErrorType.UNAUTHORISED_FEE,
            min(checked.computed, left),
            steps,
            explanation,
            rule,
        )
        used[name] += checked.owed
        owed += checked.owed
    return owed


def _check_discount(
    terms: _Terms,
    goods_billed: Decimal,
    goods_owed: Decimal,
    given: Decimal,
    findings: list[Finding],
) -> Decimal:
    """Returns the discount the buyer should end up with."""
    rule, _ = terms.find("discount", None, None)
    if not isinstance(rule, Discount):
        return given
    due = ZERO
    if goods_owed >= rule.min_goods_subtotal:
        due = money(goods_owed * rule.percent / 100)
    if due - given > CENT:
        findings.append(
            Finding(
                error_type=ErrorType.MISSED_DISCOUNT,
                line_no=None,
                billed=goods_owed - given,
                expected=goods_owed - due,
                overbilled=due - given,
                clause_id=rule.clause_id,
                quote=rule.quote,
                calculation=[
                    _step("Discount due", f"{goods_owed} x {rule.percent} / 100", due),
                    _step("Discount missing", f"{due} - {given}", due - given),
                ],
                explanation=f"A {rule.percent}% discount is due on goods of {goods_owed}; "
                f"{given} was given.",
            )
        )
        return due
    # A volunteered discount stands, less the share that went with the overcharge.
    on_overcharge = money(goods_billed * rule.percent / 100) - money(
        goods_owed * rule.percent / 100
    )
    return max(min(due, given), given - on_overcharge)


def _duplicate_of(invoice: Invoice, case: CaseFile) -> PastInvoice | None:
    def number(text: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", text.upper())

    def contents(lines: list[InvoiceLine]) -> Counter[tuple[object, ...]]:
        return Counter(
            (x.kind, x.sku or normalise_name(x.description), x.quantity, x.unit_price, x.amount)
            for x in lines
        )

    for past in case.past_invoices:
        same_number = number(past.invoice_number) == number(invoice.invoice_number)
        if same_number and past.total == invoice.total:
            return past

    order = case.order
    if order is None:
        return None
    on_order = [p for p in case.past_invoices if p.purchase_order_id == order.id]
    needed: defaultdict[str, Decimal] = defaultdict(Decimal)
    for bill in [invoice.lines, *(p.lines for p in on_order)]:
        for line in bill:
            if line.kind is LineKind.GOODS and line.sku:
                needed[line.sku] += line.quantity
    deliveries = [d for d in case.deliveries if d.purchase_order_id == order.id]
    if not deliveries:
        return None
    delivered: defaultdict[str, Decimal] = defaultdict(Decimal)
    for delivery in deliveries:
        for item in delivery.lines:
            delivered[item.sku] += item.quantity
    mine = {x.sku for x in invoice.lines if x.kind is LineKind.GOODS and x.sku}
    if all(needed[sku] <= delivered[sku] for sku in mine):
        return None
    for past in on_order:
        if past.total == invoice.total and contents(past.lines) == contents(invoice.lines):
            return past
    return None


def _header_findings(invoice: Invoice) -> list[Finding]:
    line_sum = sum((line.amount for line in invoice.lines), ZERO)
    # An understated subtotal overcharges nobody, so tax and total are read against the lines.
    base = max(invoice.subtotal, line_sum)
    tax_due = money(base * invoice.tax_rate_percent / 100)
    tax = max(invoice.tax, tax_due)
    checks = [
        (
            "Subtotal",
            invoice.subtotal,
            line_sum,
            " + ".join(str(line.amount) for line in invoice.lines) or "0",
        ),
        ("Tax", invoice.tax, tax_due, f"{base} x {invoice.tax_rate_percent} / 100"),
        ("Total", invoice.total, base + tax, f"{base} + {tax}"),
    ]
    return [
        Finding(
            error_type=ErrorType.ARITHMETIC_ERROR,
            line_no=None,
            billed=stated,
            expected=due,
            overbilled=stated - due,
            clause_id=None,
            quote=None,
            calculation=[
                _step(f"{name} recomputed", expression, due),
                _step("Overstated by", f"{stated} - {due}", stated - due),
            ],
            explanation=f"{name} is stated as {stated} but works out to {due}.",
        )
        for name, stated, due, expression in checks
        if stated - due > CENT
    ]


def _duplicate(invoice: Invoice, past: PastInvoice, order: PurchaseOrder | None) -> Assessment:
    finding = Finding(
        error_type=ErrorType.DUPLICATE_INVOICE,
        line_no=None,
        billed=invoice.subtotal,
        expected=ZERO,
        overbilled=invoice.subtotal,
        clause_id=None,
        quote=None,
        record_ids=[past.id, *([order.id] if order else [])],
        calculation=[_step("Already billed", f"{invoice.subtotal} - 0.00", invoice.subtotal)],
        explanation=f"This repeats invoice {past.invoice_number} of {past.invoice_date}.",
    )
    return Assessment(
        billed=invoice.subtotal,
        expected=ZERO,
        overbilled=invoice.subtotal,
        findings=[finding],
        open_questions=[],
    )


def assess(
    invoice: Invoice, rules: list[Rule], clauses: dict[str, Clause], case: CaseFile
) -> Assessment:
    order = case.order
    duplicate = _duplicate_of(invoice, case)
    if duplicate and invoice.subtotal > 0:
        return _duplicate(invoice, duplicate, order)

    findings: list[Finding] = []
    questions: list[OpenQuestion] = []
    # a "discount" that adds money is a charge
    fees = [
        x
        for x in invoice.lines
        if x.kind is LineKind.FEE or (x.kind is LineKind.DISCOUNT and x.amount > 0)
    ]
    goods = [x for x in invoice.lines if x.kind is LineKind.GOODS]
    line_sum = sum((x.amount for x in invoice.lines), ZERO)

    if order is None:
        questions.append(
            OpenQuestion(
                code="purchase_order_not_found",
                detail=f"No purchase order matches reference {invoice.po_reference!r}.",
            )
        )
        for line in [*goods, *fees]:
            _Line(line, findings)
        lines_over = sum((f.overbilled for f in findings), ZERO)
    else:
        terms = _Terms(rules, clauses, order, invoice.invoice_date, questions)
        if not any(
            c.contract_id == order.contract_id and _in_force(c, invoice.invoice_date)
            for c in clauses.values()
        ):
            questions.append(
                OpenQuestion(
                    code="no_contract_in_force",
                    detail=f"Contract {order.contract_id} has no clause in force on "
                    f"{invoice.invoice_date}.",
                )
            )
        goods_billed = sum((x.amount for x in goods), ZERO)
        fees_billed = sum((x.amount for x in fees), ZERO)
        # a credit for returns or damage is not the contract's discount
        given = -sum(
            (
                x.amount
                for x in invoice.lines
                if x.kind is LineKind.DISCOUNT
                and x.amount <= 0
                and DISCOUNT_WORDING.search(x.description)
            ),
            ZERO,
        )
        goods_owed = _check_goods(goods, terms, case, order, findings, questions)
        fees_owed = _check_fees(fees, terms, goods_owed, findings, questions)
        discount_owed = (
            _check_discount(terms, goods_billed, goods_owed, given, findings) if goods else given
        )
        lines_over = (goods_billed + fees_billed - given) - (goods_owed + fees_owed - discount_owed)

    header = _header_findings(invoice)
    header_over = sum((f.overbilled for f in header), ZERO)
    billed = line_sum + header_over
    overbilled = lines_over + header_over
    return Assessment(
        billed=billed,
        expected=billed - overbilled,
        overbilled=overbilled,
        findings=findings + header,
        open_questions=questions,
    )
