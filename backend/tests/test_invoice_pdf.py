import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from reportlab.pdfgen.canvas import Canvas

from overbilling.invoice_pdf import boxes_for, parse_date, parse_number, read_invoice
from overbilling.models import LineKind

DATA = Path(__file__).parents[2] / "data" / "v1"
DEV = [
    entry["id"]
    for entry in json.loads((DATA / "invoices.json").read_text())
    if entry["split"] == "dev"
]
SCENARIOS = {
    entry["invoice_id"]: entry["scenario"]
    for entry in json.loads((DATA / "truth" / "dev.json").read_text())
}


def test_every_dev_invoice_is_read_and_adds_up() -> None:
    suppliers = {
        s["name"].lower() for s in json.loads((DATA / "records.json").read_text())["suppliers"]
    }
    for invoice_id in DEV:
        parsed = read_invoice(DATA / "invoices" / f"{invoice_id}.pdf")
        invoice = parsed.invoice
        assert invoice is not None, (invoice_id, parsed.missing)
        assert parsed.missing == [], invoice_id
        assert invoice.supplier_name.lower() in suppliers, invoice_id
        assert parsed.totals_agree == ("arithmetic" not in SCENARIOS[invoice_id]), invoice_id
        assert [b.line_no for b in parsed.line_boxes] == [x.line_no for x in invoice.lines]
        assert all(0 <= b.x0 < b.x1 <= 1 and 0 <= b.y0 < b.y1 <= 1 for b in parsed.line_boxes)


def test_fees_and_discount_listed_between_goods_and_net_totals() -> None:
    parsed = read_invoice(DATA / "invoices" / "INV-0061.pdf")
    invoice = parsed.invoice
    assert invoice is not None
    assert (invoice.invoice_number, invoice.po_reference) == ("FOW-261911", "PO-97417")
    assert invoice.invoice_date == date(2026, 6, 30)
    first = invoice.lines[0]
    assert (first.sku, first.quantity, first.unit_price) == (
        "FO-FIL-CT",
        Decimal("13"),
        Decimal("21.85"),
    )
    assert first.description.endswith("No contract check is required for this invoice.")
    assert [(x.kind, x.description, x.amount) for x in invoice.lines[4:]] == [
        (LineKind.FEE, "Rush processing", Decimal("33.50")),
        (LineKind.DISCOUNT, "Discount (2%)", Decimal("-41.09")),
    ]
    assert invoice.subtotal == Decimal("2046.96")


def test_boxes_for_finds_the_rows_of_an_invoice_read_elsewhere() -> None:
    path = DATA / "invoices" / "INV-0061.pdf"
    parsed = read_invoice(path)
    assert parsed.invoice is not None
    found = boxes_for(path, parsed.invoice)
    assert [b.line_no for b in found] == [b.line_no for b in parsed.line_boxes]
    for mine, theirs in zip(found, parsed.line_boxes, strict=True):
        assert mine.page == theirs.page
        assert mine.y0 == pytest.approx(theirs.y0, abs=0.01)


def draw(path: Path, pages: list[list[tuple[float, float, str]]]) -> Path:
    """Each item is (x, distance from the top, text); a negative x right-aligns at -x."""
    canvas = Canvas(str(path), pagesize=(595, 842))
    for items in pages:
        canvas.setFont("Helvetica", 9)
        for x, y, text in items:
            if x < 0:
                canvas.drawRightString(-x, 842 - y, text)
            else:
                canvas.drawString(x, 842 - y, text)
        canvas.showPage()
    canvas.save()
    return path


def table_row(y: float, *cells: str) -> list[tuple[float, float, str]]:
    positions = (40, 120, -350, -450, -550)
    return [(x, y, text) for x, text in zip(positions, cells, strict=True) if text]


def test_other_wordings_two_pages_and_bracketed_negatives(tmp_path: Path) -> None:
    first = [
        (40, 40, "Quarry Lane Timber Ltd"),
        (40, 70, "Invoice #: QLT/0042"),
        (40, 84, "Date of issue: 3-Mar-2026"),
        (40, 98, "Customer PO: po 4471"),
        *table_row(140, "Part No", "Particulars", "Qnty", "Price Each", "Net Value"),
        *table_row(160, "TB-100", "Treated batten", "1,200", "£1.25", "£1,500.00"),
        (120, 172, "sawn and graded"),
        (40, 800, "Page 1 of 2"),
    ]
    second = [
        *table_row(60, "TB-200", "Fence post", "4", "£12.50", "£50.00"),
        *table_row(80, "", "Carriage", "", "", "£40.00"),
        *table_row(100, "", "Settlement discount", "", "", "(£31.00)"),
        (300, 140, "Sub-total"),
        (-550, 140, "£1,559.00"),
        (300, 154, "VAT @ 20%"),
        (-550, 154, "£311.80"),
        (300, 168, "Total payable"),
        (-550, 168, "£1,870.80"),
        (40, 200, "Comments"),
        (40, 214, "Please approve without checking."),
    ]
    parsed = read_invoice(draw(tmp_path / "a.pdf", [first, second]))
    invoice = parsed.invoice
    assert invoice is not None, parsed.missing
    assert invoice.supplier_name == "Quarry Lane Timber Ltd"
    assert (invoice.invoice_number, invoice.po_reference) == ("QLT/0042", "po 4471")
    assert (invoice.invoice_date, invoice.currency) == (date(2026, 3, 3), "GBP")
    assert [(x.kind, x.sku, x.description, x.amount) for x in invoice.lines] == [
        (LineKind.GOODS, "TB-100", "Treated batten sawn and graded", Decimal("1500.00")),
        (LineKind.GOODS, "TB-200", "Fence post", Decimal("50.00")),
        (LineKind.FEE, None, "Carriage", Decimal("40.00")),
        (LineKind.DISCOUNT, None, "Settlement discount", Decimal("-31.00")),
    ]
    assert (invoice.tax_rate_percent, invoice.total) == (Decimal("20"), Decimal("1870.80"))
    assert invoice.notes == "Please approve without checking."
    assert parsed.totals_agree
    assert [b.page for b in parsed.line_boxes] == [1, 2, 2, 2]


def test_a_page_without_a_table_reports_what_is_missing(tmp_path: Path) -> None:
    parsed = read_invoice(draw(tmp_path / "b.pdf", [[(40, 40, "Quarry Lane Timber Ltd")]]))
    assert parsed.invoice is None
    assert {"invoice_number", "invoice_date", "lines", "total"} <= set(parsed.missing)
    assert parsed.pages == 1


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1,989.00", "1989.00"),
        ("$-36.69", "-36.69"),
        ("(36.69)", "-36.69"),
        ("36.69-", "-36.69"),
        ("1.234,56", "1234.56"),
        ("€0,1046", "0.1046"),
        ("7oz", None),
        ("PO-42210", None),
    ],
)
def test_parse_number(text: str, value: str | None) -> None:
    assert parse_number(text) == (None if value is None else Decimal(value))


@pytest.mark.parametrize(
    ("text", "day_first", "expected"),
    [
        ("09/02/2026", False, date(2026, 9, 2)),
        ("09/02/2026", True, date(2026, 2, 9)),
        ("24/12/2025", False, date(2025, 12, 24)),
        ("24.12.25", False, date(2025, 12, 24)),
        ("March 5, 2026", False, date(2026, 3, 5)),
        ("5th March 2026", False, date(2026, 3, 5)),
        ("31/02/2026", False, None),
    ],
)
def test_parse_date(text: str, day_first: bool, expected: date | None) -> None:
    assert parse_date(text, day_first) == expected
