"""The model's second reading of an invoice, accepted only if the PDF text bears it out."""

import re
from collections import Counter
from datetime import date
from decimal import Decimal

from overbilling.engine import money, normalise_name
from overbilling.invoice_pdf import (
    DAY_MONTH,
    ISO_DATE,
    MONTH_DAY,
    NUMERIC_DATE,
    ParsedInvoice,
    parse_date,
    parse_number,
)
from overbilling.llm.wire import InvoiceWire, number
from overbilling.models import Invoice, InvoiceLine, LineKind

FIGURE = re.compile(r"\d[\d.,']*")
# What the parser reports missing when it simply could not find something. Anything else in
# `missing` is an objection to the page itself, which a second reading cannot settle.
FIELDS = {"invoice_number", "supplier_name", "invoice_date", "po_reference", "lines", "total"}
TOTAL_ROW = re.compile(r"\b(?:total|amount due|balance due|payable)\b", re.IGNORECASE)
CURRENCY_CODE = re.compile(r"\b(?:USD|GBP|EUR|CAD|AUD)\b")
SYMBOLS = {"$": {"USD", "CAD", "AUD"}, "£": {"GBP"}, "€": {"EUR"}}


def _numbers(text: str) -> list[Decimal]:
    values = (parse_number(token.rstrip(".,'")) for token in FIGURE.findall(text))
    return [value for value in values if value is not None]


def figures(text: str) -> set[Decimal]:
    """Every number written in digits, whatever its separators."""
    return set(_numbers(text))


def objections(parsed: ParsedInvoice) -> list[str]:
    return [reason for reason in parsed.missing if reason not in FIELDS]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _currency_printed(currency: str | None, text: str) -> bool:
    printed = set(CURRENCY_CODE.findall(text))
    for symbol, codes in SYMBOLS.items():
        if symbol in text:
            printed |= codes
    return (currency or "USD") in printed or (currency is None and not printed)


def _dates(text: str) -> set[date | None]:
    return {
        parse_date(match[0], day_first)
        for pattern in (ISO_DATE, DAY_MONTH, MONTH_DAY, NUMERIC_DATE)
        for match in pattern.finditer(text)
        for day_first in (False, True)
    }


def verified_reading(wire: InvoiceWire, text: str) -> Invoice | None:
    """None if fields are missing or anything in the reading is not printed in the text."""
    required = (
        wire.supplier_name,
        wire.invoice_number,
        wire.invoice_date,
        wire.total,
        wire.lines,
    )
    if not all(required):
        return None
    assert wire.supplier_name and wire.invoice_number and wire.invoice_date and wire.total
    words = " ".join(text.split()).lower()
    vocabulary = set(_words(text))
    printed = figures(text)

    def seen(value: str, *, default: Decimal | None = None) -> Decimal:
        figure = number(value)
        if abs(figure) not in printed and figure != default:
            raise ValueError(f"{value} is not printed on the invoice")
        return figure

    def written(value: str) -> str:
        if " ".join(value.split()).lower() not in words:
            raise ValueError(f"{value!r} is not printed on the invoice")
        return value

    def described(description: str) -> str:
        if not set(_words(description)) <= vocabulary:
            raise ValueError(f"{description!r} is not printed on the invoice")
        return description

    try:
        if not _currency_printed(wire.currency, text):
            raise ValueError("the currency is not printed on the invoice")
        issued = date.fromisoformat(wire.invoice_date)
        if issued not in _dates(text):
            raise ValueError("the invoice date is not printed on the invoice")
        if normalise_name(wire.supplier_name) not in normalise_name(text):
            raise ValueError("the supplier is not named on the invoice")
        lines = [
            InvoiceLine(
                line_no=index,
                kind=LineKind(line.kind),
                sku=written(line.sku) if line.sku else None,
                description=described(line.description),
                quantity=seen(line.quantity, default=Decimal(1)),
                unit=line.unit or "each",
                unit_price=seen(line.unit_price),
                amount=seen(line.amount),
            )
            for index, line in enumerate(wire.lines, start=1)
        ]
        total = seen(wire.total)
        tax = seen(wire.tax or "0", default=Decimal(0))
        rate = seen(wire.tax_rate_percent or "0", default=Decimal(0))
        subtotal = seen(wire.subtotal) if wire.subtotal else total - tax
        return Invoice(
            invoice_number=written(wire.invoice_number),
            supplier_name=wire.supplier_name,
            invoice_date=issued,
            po_reference=written(wire.po_reference) if wire.po_reference else None,
            currency=wire.currency or "USD",
            lines=lines,
            subtotal=subtotal,
            tax_rate_percent=rate,
            tax=tax,
            total=total,
        )
    except ValueError:
        return None


def adds_up(invoice: Invoice) -> bool:
    cent = Decimal("0.01")
    tax_due = money(invoice.subtotal * invoice.tax_rate_percent / 100)
    return (
        all(abs(x.amount - x.quantity * x.unit_price) <= cent for x in invoice.lines)
        and abs(sum((x.amount for x in invoice.lines), Decimal(0)) - invoice.subtotal) <= cent
        and abs(tax_due - invoice.tax) <= cent
        and abs(invoice.subtotal + invoice.tax - invoice.total) <= cent
    )


def _total_is_printed(invoice: Invoice, rows: list[str]) -> bool:
    """The total is the largest figure on any row labelled as a total."""
    labelled: set[Decimal] = set()
    for row in rows:
        if TOTAL_ROW.search(row):
            for pattern in (ISO_DATE, DAY_MONTH, MONTH_DAY, NUMERIC_DATE):
                row = pattern.sub(" ", row)
            labelled |= figures(row)
    return bool(labelled) and invoice.total == max(labelled)


def _on_row(line: InvoiceLine, row: str, *, separately: bool) -> bool:
    wanted = [abs(line.unit_price), abs(line.amount)]
    if line.quantity != 1:
        wanted.append(abs(line.quantity))
    if not separately:
        return set(wanted) <= figures(row)
    if line.sku:
        # the digits of an item code are not a figure of the line
        row = re.sub(re.escape(line.sku), " ", row, flags=re.IGNORECASE)
    return Counter(wanted) <= Counter(_numbers(row))


def _line_is_printed(line: InvoiceLine, rows: list[str], *, separately: bool = False) -> bool:
    """Its figures stand on the row naming the item, or the row next to it.

    With separately, each figure needs a printing of its own: a price equal to the amount
    must be there twice.
    """
    described = _words(line.description)
    for index, row in enumerate(rows):
        named = line.sku.lower() in row.lower() if line.sku else False
        opening = described[:3]
        if not named and not (opening and set(opening) <= set(_words(row))):
            continue
        near = rows[max(index - 1, 0) : index + 2]
        wrapped = set(_words(" ".join(rows[max(index - 1, 0) : index + 3])))
        if set(described) <= wrapped and any(_on_row(line, r, separately=separately) for r in near):
            return True
    return False


def stands_alone(invoice: Invoice, text: str) -> bool:
    """Whether a reading with no code reading beside it is laid out on the page as claimed."""
    rows = text.splitlines()
    return _total_is_printed(invoice, rows) and all(
        _line_is_printed(line, rows) for line in invoice.lines
    )


def same_totals(first: Invoice, second: Invoice) -> bool:
    def totals(invoice: Invoice) -> tuple[Decimal, ...]:
        return invoice.subtotal, invoice.tax_rate_percent, invoice.tax, invoice.total

    return totals(first) == totals(second)


def changed_lines(first: Invoice, second: Invoice) -> list[InvoiceLine]:
    """The lines of the second reading whose figures the first one does not have."""

    def key(line: InvoiceLine) -> tuple[object, ...]:
        return line.sku, line.quantity, line.unit_price, line.amount

    unmatched = Counter(map(key, first.lines))
    changed = []
    for line in second.lines:
        if unmatched[key(line)]:
            unmatched[key(line)] -= 1
        else:
            changed.append(line)
    return changed


def reconcile(parsed: ParsedInvoice, second: Invoice | None) -> Invoice | None:
    """The reading to go on with. The second one can only repair lines the parser mis-read."""
    first = parsed.invoice
    if second is None or objections(parsed):
        return first
    if first is None:
        if not stands_alone(second, parsed.text):
            return None
        return second.model_copy(update={"notes": ""})
    if not parsed.totals_agree and adds_up(second) and same_totals(first, second):
        rows = parsed.text.splitlines()
        changed = changed_lines(first, second)
        if all(_line_is_printed(line, rows, separately=line in changed) for line in second.lines):
            return second.model_copy(update={"notes": first.notes})
    if first.po_reference is None:
        return first.model_copy(update={"po_reference": second.po_reference})
    return first
