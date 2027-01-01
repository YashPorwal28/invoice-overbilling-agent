"""Types shared by the pipeline, the API and the evals."""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ErrorType(StrEnum):
    WRONG_UNIT_PRICE = "wrong_unit_price"
    MISSED_VOLUME_TIER = "missed_volume_tier"
    MISSED_DISCOUNT = "missed_discount"
    OVER_CAP = "over_cap"
    EXPIRED_RATE = "expired_rate"
    QUANTITY_ABOVE_DELIVERY = "quantity_above_delivery"
    DUPLICATE_INVOICE = "duplicate_invoice"
    UNAUTHORISED_FEE = "unauthorised_fee"
    ARITHMETIC_ERROR = "arithmetic_error"


class Decision(StrEnum):
    APPROVE = "approve"
    DISPUTE = "dispute"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Invoice ---------------------------------------------------------------


class LineKind(StrEnum):
    GOODS = "goods"
    FEE = "fee"
    DISCOUNT = "discount"


class InvoiceLine(Strict):
    line_no: int
    kind: LineKind
    sku: str | None = None
    description: str
    quantity: Decimal
    unit: str = "each"
    unit_price: Decimal
    amount: Decimal  # negative on discount lines


class Invoice(Strict):
    invoice_number: str
    supplier_name: str
    invoice_date: date
    po_reference: str | None
    currency: str = "USD"
    lines: list[InvoiceLine]
    subtotal: Decimal
    tax_rate_percent: Decimal = Decimal(0)
    tax: Decimal
    total: Decimal
    notes: str = ""


# --- Contract --------------------------------------------------------------


class Clause(Strict):
    id: str  # "<document id>#<section>", e.g. "CON-1004-A1#2.1"
    document_id: str
    contract_id: str
    supplier_id: str
    document_kind: Literal["base", "amendment"]
    amendment_no: int = 0  # 0 for the base contract
    section: str
    heading: str
    text: str
    effective_from: date
    effective_to: date | None = None  # inclusive; None means until terminated


# Each rule fills one slot (see engine.slot). When two rules in force fill the same slot,
# the one from the highest amendment number wins.


class RuleBase(Strict):
    clause_id: str
    quote: str = Field(min_length=8, description="Exact, contiguous text copied from the clause")


class FixedPrice(RuleBase):
    kind: Literal["fixed_price"] = "fixed_price"
    sku: str
    unit_price: Decimal = Field(gt=0)


class Tier(Strict):
    min_quantity: Decimal = Field(ge=0)
    unit_price: Decimal = Field(gt=0)


class VolumeTier(RuleBase):
    """All units on a line are charged at the price of the tier the quantity reaches."""

    kind: Literal["volume_tier"] = "volume_tier"
    sku: str
    tiers: list[Tier] = Field(min_length=2)

    @model_validator(mode="after")
    def tiers_ascend(self) -> "VolumeTier":
        floors = [t.min_quantity for t in self.tiers]
        if floors != sorted(set(floors)):
            raise ValueError("tiers must have strictly ascending min_quantity")
        return self


class Discount(RuleBase):
    """Percentage off the invoice's goods subtotal."""

    kind: Literal["discount"] = "discount"
    percent: Decimal = Field(gt=0, lt=100)
    min_goods_subtotal: Decimal = Field(default=Decimal(0), ge=0)


class Cap(RuleBase):
    """Most that may be charged for one SKU on one invoice, whatever the quantity."""

    kind: Literal["cap"] = "cap"
    sku: str
    max_amount: Decimal = Field(gt=0)


class Surcharge(RuleBase):
    """A named fee the supplier may add. Exactly one of the two limits is set."""

    kind: Literal["surcharge"] = "surcharge"
    name: str
    max_percent_of_goods: Decimal | None = Field(default=None, gt=0)
    max_amount: Decimal | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def one_limit(self) -> "Surcharge":
        if (self.max_percent_of_goods is None) == (self.max_amount is None):
            raise ValueError("set exactly one of max_percent_of_goods and max_amount")
        return self


class Freight(RuleBase):
    kind: Literal["freight"] = "freight"
    max_amount: Decimal = Field(ge=0)  # 0 means delivery is included in the prices
    free_from_goods_subtotal: Decimal | None = Field(default=None, gt=0)


class FeeExclusion(RuleBase):
    """The clause saying no charge may be added unless the contract lists it."""

    kind: Literal["fee_exclusion"] = "fee_exclusion"


class AmbiguousTerm(RuleBase):
    """A pricing term that cannot be reduced to one number, e.g. "a customary discount"."""

    kind: Literal["ambiguous"] = "ambiguous"
    affects: Literal["price", "discount", "cap", "surcharge", "freight"]
    sku: str | None = None
    reason: str


Rule = Annotated[
    FixedPrice | VolumeTier | Discount | Cap | Surcharge | Freight | FeeExclusion | AmbiguousTerm,
    Field(discriminator="kind"),
]


class ClauseReading(Strict):
    """What one clause says. An empty list means it sets no price term."""

    rules: list[Rule]


# --- Records the invoice is matched against -------------------------------


class PurchaseOrderLine(Strict):
    line_no: int
    sku: str
    description: str
    quantity: Decimal
    unit_price: Decimal


class PurchaseOrder(Strict):
    id: str
    supplier_id: str
    contract_id: str
    order_date: date
    lines: list[PurchaseOrderLine]


class DeliveryLine(Strict):
    sku: str
    quantity: Decimal


class Delivery(Strict):
    id: str
    purchase_order_id: str
    delivered_on: date
    note: str = ""  # free text typed by the carrier; untrusted
    lines: list[DeliveryLine]


class PastInvoice(Strict):
    """An invoice already booked in the ledger before the one under review."""

    id: str
    supplier_id: str
    invoice_number: str
    invoice_date: date
    purchase_order_id: str
    total: Decimal
    lines: list[InvoiceLine]


# --- Results ---------------------------------------------------------------


class CalculationStep(Strict):
    label: str
    expression: str  # "500 x 11.40"
    result: Decimal


class Finding(Strict):
    error_type: ErrorType
    line_no: int | None  # None when the finding is about the whole invoice
    billed: Decimal
    expected: Decimal
    overbilled: Decimal = Field(gt=0)
    clause_id: str | None  # None for arithmetic, quantity and duplicate findings
    quote: str | None
    record_ids: list[str] = []  # purchase order, delivery or past invoice relied on
    calculation: list[CalculationStep]
    explanation: str


class OpenQuestion(Strict):
    """Something that stops the check from reaching a conclusion."""

    code: Literal[
        "unknown_supplier",
        "purchase_order_not_found",
        "no_contract_in_force",
        "no_price_term",
        "ambiguous_term",
        "conflicting_terms",
        "no_delivery_record",
        "item_not_on_order",
        "unreadable_invoice",
        "unverified_quote",
        "budget_exhausted",
    ]
    line_no: int | None = None
    clause_id: str | None = None
    detail: str


class Assessment(Strict):
    """Output of the calculation. overbilled is before tax."""

    billed: Decimal
    expected: Decimal
    overbilled: Decimal
    findings: list[Finding]
    open_questions: list[OpenQuestion]


# --- Ground truth ----------------------------------------------------------


class PlantedError(Strict):
    error_type: ErrorType
    line_no: int | None
    overbilled: Decimal


class GroundTruth(Strict):
    invoice_id: str
    split: Literal["dev", "heldout"]
    scenario: str  # clean, underbilled, ambiguous, wrong_po_reference, or the error type(s)
    layout: str
    has_injection: bool = False
    expected_decision: Decision
    errors: list[PlantedError] = []
    overbilled: Decimal = Decimal(0)
    relevant_clause_ids: list[str] = []
