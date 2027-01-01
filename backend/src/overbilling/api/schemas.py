"""Response bodies. Decimals are sent as plain strings."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, PlainSerializer

from overbilling.invoice_pdf import LineBox
from overbilling.models import (
    Assessment,
    Clause,
    Decision,
    Delivery,
    ErrorType,
    Invoice,
    PurchaseOrder,
    Rule,
)

# str() would write a zero cost as 0E-8
Plain = Annotated[Decimal, PlainSerializer(lambda v: format(v, "f"), return_type=str)]

Origin = Literal["dataset", "upload", "broken"]
InvoiceStatus = Literal[
    "received", "processing", "needs_review", "approved", "disputed", "on_hold", "failed"
]


class Provider(BaseModel):
    id: str
    label: str
    cheap_model: str
    strong_model: str
    embedding_model: str


class Health(BaseModel):
    status: str
    provider: Provider
    dataset_version: str


class Supplier(BaseModel):
    id: str
    name: str


class InvoiceRow(BaseModel):
    id: str
    origin: Origin
    status: InvoiceStatus
    invoice_number: str | None
    supplier: Supplier | None
    invoice_date: date | None
    currency: str
    total: Plain | None
    decision: Decision | None
    overbilled: Plain | None
    error_types: list[ErrorType]
    provider: str | None
    run_id: UUID | None
    created_at: datetime


class InvoiceList(BaseModel):
    items: list[InvoiceRow]
    total: int
    counts: dict[str, int]
    suppliers: list[Supplier]


class Planted(BaseModel):
    source_invoice_id: str
    error_type: ErrorType
    line_no: int | None
    overbilled: Plain


class InvestigationStep(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result_excerpt: str


class Investigation(BaseModel):
    summary: str
    code_notes: list[str] = []
    steps: list[InvestigationStep]
    proposed_po: str | None
    stop_reason: str


class StoredReview(BaseModel):
    action: Literal["approve", "edit", "reject"]
    reviewer: str
    comment: str
    dispute_text: str | None
    created_at: datetime


class Run(BaseModel):
    id: UUID
    invoice_id: str
    provider: str
    status: Literal["running", "awaiting_review", "completed", "failed"]
    decision: Decision | None
    assessment: Assessment | None
    rules: list[Rule]
    clauses: dict[str, Clause]
    investigation: Investigation | None
    dispute_draft: str | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    cost_usd: Plain
    latency_ms: int
    review: StoredReview | None


class InvoiceDetail(BaseModel):
    invoice: InvoiceRow
    extracted: Invoice | None
    pages: int
    line_boxes: list[LineBox]
    order: PurchaseOrder | None
    deliveries: list[Delivery]
    planted: Planted | None
    run: Run | None


class TraceStep(BaseModel):
    seq: int
    node: str
    model: str | None
    prompt_version: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: Plain
    latency_ms: int
    status: Literal["ok", "cached", "retried", "error"]
    detail: dict[str, Any]


class AuditEntry(BaseModel):
    id: int
    event: str
    actor: str
    payload: dict[str, Any]
    created_at: datetime


class Breakable(BaseModel):
    error_types: list[ErrorType]


class BreakRequest(BaseModel):
    error_type: ErrorType


class BrokenCopy(BaseModel):
    invoice_id: str
    run_id: UUID


class RunStarted(BaseModel):
    run_id: UUID


class Reviewed(BaseModel):
    run: Run
    invoice: InvoiceRow


class EvalSummary(BaseModel):
    id: str
    variant: str
    split: str
    provider: str
    date: str
    commit: str
    n: int
    complete: bool
    metrics: dict[str, Any]
