"""The shapes asked of a model, and their conversion into the domain types.

OpenAI's strict schemas allow no discriminated unions, defaults or Decimal patterns, so these
are flat, every field is required, and numbers travel as strings.
"""

from decimal import Decimal
from typing import Any, Literal

from pydantic import TypeAdapter

from overbilling.invoice_pdf import parse_number
from overbilling.models import Rule, Strict


class TierWire(Strict):
    min_quantity: str
    unit_price: str


class RuleWire(Strict):
    kind: Literal[
        "fixed_price",
        "volume_tier",
        "discount",
        "cap",
        "surcharge",
        "freight",
        "fee_exclusion",
        "ambiguous",
    ]
    quote: str
    sku: str | None
    unit_price: str | None
    tiers: list[TierWire] | None
    percent: str | None
    min_goods_subtotal: str | None
    max_amount: str | None
    name: str | None
    max_percent_of_goods: str | None
    free_from_goods_subtotal: str | None
    affects: Literal["price", "discount", "cap", "surcharge", "freight"] | None
    reason: str | None


class ClauseWire(Strict):
    rules: list[RuleWire]


class LineWire(Strict):
    kind: Literal["goods", "fee", "discount"]
    sku: str | None
    description: str
    quantity: str
    unit: str | None
    unit_price: str
    amount: str


class InvoiceWire(Strict):
    supplier_name: str | None
    invoice_number: str | None
    invoice_date: str | None
    po_reference: str | None
    currency: str | None
    subtotal: str | None
    tax_rate_percent: str | None
    tax: str | None
    total: str | None
    lines: list[LineWire]


class LetterWire(Strict):
    opening: str
    closing: str


class FinishWire(Strict):
    summary: str
    proposed_purchase_order_id: str | None
    extra_clause_ids: list[str]


FIELDS = {
    "fixed_price": ("sku", "unit_price"),
    "volume_tier": ("sku", "tiers"),
    "discount": ("percent", "min_goods_subtotal"),
    "cap": ("sku", "max_amount"),
    "surcharge": ("name", "max_percent_of_goods", "max_amount"),
    "freight": ("max_amount", "free_from_goods_subtotal"),
    "fee_exclusion": (),
    "ambiguous": ("affects", "sku", "reason"),
}
NUMERIC = {
    "unit_price",
    "percent",
    "min_goods_subtotal",
    "max_amount",
    "max_percent_of_goods",
    "free_from_goods_subtotal",
    "min_quantity",
}
RULE: TypeAdapter[Rule] = TypeAdapter(Rule)


def number(text: str) -> Decimal:
    value = parse_number(text)
    if value is None:
        raise ValueError(f"not a number: {text!r}")
    return value


def _value(field: str, value: Any) -> Any:
    if field == "tiers" and value is not None:
        return [{key: number(item) for key, item in tier.items()} for tier in value]
    if field in NUMERIC and value is not None:
        return number(value)
    return value


def to_rule(wire: RuleWire, clause_id: str) -> Rule:
    """Raises ValueError when the fields do not make a rule of that kind."""
    given = wire.model_dump()
    fields = {name: _value(name, given[name]) for name in FIELDS[wire.kind]}
    if wire.kind == "discount" and fields["min_goods_subtotal"] is None:
        del fields["min_goods_subtotal"]
    return RULE.validate_python(
        {"kind": wire.kind, "clause_id": clause_id, "quote": wire.quote, **fields}
    )


def from_rule(rule: Rule) -> RuleWire:
    given = rule.model_dump(mode="json", exclude={"clause_id"})
    return RuleWire.model_validate({name: given.get(name) for name in RuleWire.model_fields})
