"""The dispute letter: the model writes two paragraphs, code writes everything with a figure."""

import re
from decimal import Decimal

from overbilling.llm import SchemaFailure
from overbilling.llm.meter import BudgetExceeded, Meter
from overbilling.llm.wire import LetterWire
from overbilling.models import Assessment, CalculationStep, ErrorType, Invoice
from overbilling.pipeline.reading import FIGURE, figures

OPENING = "We cannot accept this invoice as billed. The points we dispute are set out below."
CLOSING = "Please send a corrected invoice or a credit note."
# as the screens name them, in frontend/src/lib/labels.ts
ERROR_NAMES = {
    ErrorType.WRONG_UNIT_PRICE: "Wrong unit price",
    ErrorType.MISSED_VOLUME_TIER: "Missed volume tier",
    ErrorType.MISSED_DISCOUNT: "Missed discount",
    ErrorType.OVER_CAP: "Over the cap",
    ErrorType.EXPIRED_RATE: "Expired rate",
    ErrorType.QUANTITY_ABOVE_DELIVERY: "More than delivered",
    ErrorType.DUPLICATE_INVOICE: "Duplicate invoice",
    ErrorType.UNAUTHORISED_FEE: "Fee not allowed",
    ErrorType.ARITHMETIC_ERROR: "Arithmetic error",
}
NUMBER = re.compile(r"\d+(?:\.\d+)?")
# Money inside a sentence: two decimals, and not part of an item code or a longer number.
SUM_IN_PROSE = re.compile(r"(?<![\w.,])(?<!\w-)\d{4,}\.\d{2}(?!\w|\.\d)")
# figures spelled out, anything about moving money, and anything that reads as an address
FORBIDDEN = re.compile(
    r"\b(?:hundred|thousand|million|dollars?|pounds?|euros?|cents?|iban|swift|bic|sort code"
    r"|(?:pre|re|over)?pay\w*|paid|remit\w*|bank\w*|account\w*|transfer\w*|wire[ds]?|wiring"
    r"|deposit\w*|cheques?|checks? payable)\b"
    r"|[$£€%@]|https?|www\b|://|\b[a-z0-9-]+\.[a-z]{2,}\b|\bdot (?:com|net|org)\b",
    re.IGNORECASE,
)


def prose_is_safe(prose: str, invoice: Invoice, assessment: Assessment) -> bool:
    """No figure the assessment does not hold, apart from the invoice number."""
    prose = prose.replace(invoice.invoice_number, " ")
    known = {assessment.billed, assessment.expected, assessment.overbilled}
    for finding in assessment.findings:
        known |= {finding.billed, finding.expected, finding.overbilled}
    if FORBIDDEN.search(prose):
        return False
    tokens = FIGURE.findall(prose)
    return all(figures(token) and figures(token) <= known for token in tokens)


def _separated(number: re.Match[str]) -> str:
    return f"{Decimal(number[0]):,}"


def _step(step: CalculationStep) -> str:
    result = f"{step.result:,}"
    if NUMBER.fullmatch(step.expression) and Decimal(step.expression) == step.result:
        return f"{step.label}: {result}"
    return f"{step.label}: {NUMBER.sub(_separated, step.expression)} = {result}"


def _body(invoice: Invoice, assessment: Assessment) -> str:
    def amount(value: Decimal) -> str:
        return f"{invoice.currency} {value:,}"

    parts = []
    for finding in assessment.findings:
        where = f"Line {finding.line_no}" if finding.line_no else "Whole invoice"
        lines = [
            f"{where}: {ERROR_NAMES[finding.error_type]}",
            f"  {SUM_IN_PROSE.sub(_separated, finding.explanation)}",
            f"  Billed {amount(finding.billed)}, due {amount(finding.expected)}, "
            f"difference {amount(finding.overbilled)}",
        ]
        lines += [f"  {SUM_IN_PROSE.sub(_separated, _step(s))}" for s in finding.calculation]
        if finding.quote:
            lines.append(f'  Contract clause {finding.clause_id}: "{finding.quote}"')
        parts.append("\n".join(lines))
    parts.append(f"Overbilled before tax: {amount(assessment.overbilled)}")
    return "\n\n".join(parts)


def write_letter(meter: Meter, invoice: Invoice, assessment: Assessment) -> tuple[str, str]:
    """The letter and where its prose came from."""
    payload = {
        "supplier_name": invoice.supplier_name,
        "invoice_number": invoice.invoice_number,
        "invoice_date": str(invoice.invoice_date),
        "problems": sorted({f.error_type.value for f in assessment.findings}),
    }
    opening, closing, source = OPENING, CLOSING, "template"

    def safe(wire: LetterWire) -> bool:
        return prose_is_safe(f"{wire.opening}\n{wire.closing}", invoice, assessment)

    try:
        wire = meter.structured(
            "write_letter", "cheap", payload, LetterWire, node="draft", accept=safe
        )
        if safe(wire):
            opening, closing, source = wire.opening.strip(), wire.closing.strip(), "model"
    except (SchemaFailure, BudgetExceeded):
        pass
    subject = f"Invoice {invoice.invoice_number} dated {invoice.invoice_date}"
    return "\n\n".join([subject, opening, _body(invoice, assessment), closing]), source
