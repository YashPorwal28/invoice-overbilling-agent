"""Contract arithmetic used to build and alter invoices.

Deliberately separate from the engine, so that ground truth does not depend on
the code it is used to grade.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from overbilling.models import (
    AmbiguousTerm,
    Cap,
    Clause,
    Delivery,
    Discount,
    FeeExclusion,
    FixedPrice,
    Freight,
    Invoice,
    InvoiceLine,
    LineKind,
    PastInvoice,
    Rule,
    Surcharge,
    VolumeTier,
)

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def percent_of(amount: Decimal, percent: Decimal) -> Decimal:
    return money(amount * percent / 100)


def slot(rule: Rule) -> str:
    match rule:
        case FixedPrice() | VolumeTier():
            return f"price:{rule.sku}"
        case Cap():
            return f"cap:{rule.sku}"
        case Surcharge():
            return f"surcharge:{rule.name.lower()}"
        case Discount():
            return "discount"
        case Freight():
            return "freight"
        case FeeExclusion():
            return "fee_exclusion"
        case AmbiguousTerm():
            if rule.affects in ("price", "cap"):
                return f"{rule.affects}:{rule.sku}"
            if rule.affects == "surcharge":
                return f"surcharge:{rule.sku}"
            return rule.affects


def in_force(rules: list[Rule], clauses: dict[str, Clause], on: date) -> dict[str, Rule]:
    """The rule filling each slot on a date: the latest amendment wins."""
    chosen: dict[str, Rule] = {}
    for rule in rules:
        clause = clauses[rule.clause_id]
        if clause.effective_from > on or (clause.effective_to and clause.effective_to < on):
            continue
        held = chosen.get(slot(rule))
        if held is None or clauses[held.clause_id].amendment_no < clause.amendment_no:
            chosen[slot(rule)] = rule
    return chosen


def tiers_of(rule: FixedPrice | VolumeTier) -> list[tuple[Decimal, Decimal]]:
    if isinstance(rule, FixedPrice):
        return [(Decimal(0), rule.unit_price)]
    return [(t.min_quantity, t.unit_price) for t in rule.tiers]


def price_at(rule: FixedPrice | VolumeTier, quantity: Decimal) -> Decimal:
    reached = [price for floor, price in tiers_of(rule) if quantity >= floor]
    return reached[-1]


def price_rule(terms: dict[str, Rule], sku: str) -> FixedPrice | VolumeTier | None:
    rule = terms.get(f"price:{sku}")
    return rule if isinstance(rule, FixedPrice | VolumeTier) else None


def goods_total(lines: list[InvoiceLine]) -> Decimal:
    return sum((x.amount for x in lines if x.kind is LineKind.GOODS), Decimal("0.00"))


def with_lines(invoice: Invoice, lines: list[InvoiceLine]) -> Invoice:
    """Renumber the lines and recompute the totals from their stated amounts."""
    numbered = [line.model_copy(update={"line_no": n}) for n, line in enumerate(lines, 1)]
    subtotal = sum((x.amount for x in numbered), Decimal("0.00"))
    tax = percent_of(subtotal, invoice.tax_rate_percent)
    return invoice.model_copy(
        update={"lines": numbered, "subtotal": subtotal, "tax": tax, "total": subtotal + tax}
    )


def available(
    sku: str, order_id: str, deliveries: list[Delivery], past_invoices: list[PastInvoice]
) -> Decimal:
    """Quantity delivered on the order and not yet billed."""
    delivered = sum(
        (
            line.quantity
            for d in deliveries
            if d.purchase_order_id == order_id
            for line in d.lines
            if line.sku == sku
        ),
        Decimal(0),
    )
    billed = sum(
        (
            line.quantity
            for p in past_invoices
            if p.purchase_order_id == order_id
            for line in p.lines
            if line.sku == sku
        ),
        Decimal(0),
    )
    return delivered - billed
