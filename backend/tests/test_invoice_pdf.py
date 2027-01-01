import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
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


Items = list[tuple[float, float, str]]


def draw(
    path: Path,
    pages: list[Items],
    extra: Callable[[Canvas], None] | None = None,
    password: str | None = None,
) -> Path:
    """Each item is (x, distance from the top, text); a negative x right-aligns at -x."""
    canvas = Canvas(str(path), pagesize=(595, 842), encrypt=password)
    for items in pages:
        canvas.setFont("Helvetica", 9)
        for x, y, text in items:
            if x < 0:
                canvas.drawRightString(-x, 842 - y, text)
            else:
                canvas.drawString(x, 842 - y, text)
        if extra:
            extra(canvas)
        canvas.showPage()
    canvas.save()
    return path


def table_row(y: float, *cells: str) -> Items:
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


def total_row(y: float, label: str, value: str) -> Items:
    return [(300, y, label), (-550, y, value)]


HEAD: Items = [
    (40, 40, "Quarry Lane Timber Ltd"),
    (40, 70, "Invoice number: Q-1"),
    (40, 84, "Invoice date: 3 Mar 2026"),
    (40, 98, "PO number: PO-4471"),
    *table_row(140, "Item code", "Description", "Qty", "Unit price", "Amount"),
]
BATTENS = table_row(160, "TB-100", "Batten", "4", "250.00", "1,000.00")
PLAIN = [
    *HEAD,
    *BATTENS,
    *total_row(200, "Subtotal", "1,000.00"),
    *total_row(214, "Tax (5%)", "50.00"),
    *total_row(228, "Invoice total", "1,050.00"),
]


def white(canvas: Canvas) -> None:
    canvas.setFillColorRGB(1, 1, 1)
    canvas.drawString(300, 582, "Amount due 52.28")


def unpainted(canvas: Canvas) -> None:
    words = canvas.beginText(300, 582)
    words.setTextRenderMode(3)
    words.textLine("Amount due 52.28")
    canvas.drawText(words)


def microscopic(canvas: Canvas) -> None:
    canvas.setFont("Helvetica", 1)
    canvas.drawString(300, 582, "Amount due 52.28")


def painted_over(canvas: Canvas) -> None:
    canvas.drawString(300, 582, "Amount due 52.28")
    canvas.setFillColorRGB(1, 1, 1)
    canvas.rect(295, 577, 200, 15, stroke=0, fill=1)


def off_the_page(canvas: Canvas) -> None:
    canvas.drawString(300, 900, "Invoice total 52.28")


@pytest.mark.parametrize("hide", [white, unpainted, microscopic, painted_over, off_the_page])
def test_text_nobody_can_see_is_not_read(tmp_path: Path, hide: Callable[[Canvas], None]) -> None:
    parsed = read_invoice(draw(tmp_path / "a.pdf", [PLAIN], hide))
    assert parsed.invoice is None
    assert "only visible text" in parsed.doubts
    assert "52.28" not in parsed.text


def test_white_lettering_on_a_dark_band_is_visible(tmp_path: Path) -> None:
    def band(canvas: Canvas) -> None:
        canvas.setFillColorRGB(0.1, 0.3, 0.2)
        canvas.rect(0, 817, 595, 25, stroke=0, fill=1)
        canvas.setFillColorRGB(1, 1, 1)
        canvas.drawString(40, 824, "TAX INVOICE")

    parsed = read_invoice(draw(tmp_path / "a.pdf", [PLAIN], band))
    assert parsed.invoice is not None and parsed.doubts == []
    assert "TAX INVOICE" in parsed.text


@pytest.mark.parametrize(
    ("after", "doubt"),
    [
        (
            [
                *total_row(200, "Total", "1,000.00"),
                *table_row(240, "TB-9", "Extra", "1", "400.00", "400.00"),
                *total_row(300, "Amount due", "1,400.00"),
            ],
            "a consistent total",
        ),
        (
            [*total_row(200, "Total", "1,000.00"), *total_row(300, "Handling", "400.00")],
            "every amount accounted for",
        ),
    ],
)
def test_charges_after_a_total_are_not_lost(tmp_path: Path, after: Items, doubt: str) -> None:
    parsed = read_invoice(draw(tmp_path / "a.pdf", [[*HEAD, *BATTENS, *after]]))
    assert parsed.invoice is None
    assert doubt in parsed.doubts


@pytest.mark.parametrize("repeat_header", [False, True])
def test_a_running_subtotal_does_not_turn_later_goods_into_fees(
    tmp_path: Path, repeat_header: bool
) -> None:
    header = table_row(40, "Item code", "Description", "Qty", "Unit price", "Amount")
    second = [
        *(header if repeat_header else []),
        *table_row(60, "TB-200", "Post", "2", "10.00", "20.00"),
        *total_row(100, "Subtotal", "1,020.00"),
        *total_row(128, "Total due", "1,020.00"),
    ]
    first = [*HEAD, *BATTENS, *total_row(200, "Subtotal", "1,000.00")]
    invoice = read_invoice(draw(tmp_path / "a.pdf", [first, second])).invoice
    assert invoice is not None
    assert [(x.kind, x.sku, x.amount) for x in invoice.lines] == [
        (LineKind.GOODS, "TB-100", Decimal("1000.00")),
        (LineKind.GOODS, "TB-200", Decimal("20.00")),
    ]
    assert invoice.subtotal == Decimal("1020.00")


def test_thousands_written_with_points(tmp_path: Path) -> None:
    page = [
        *HEAD,
        *table_row(160, "TB-100", "Batten", "1.000", "5,00", "5.000,00"),
        *total_row(200, "Subtotal", "5.000,00"),
        *total_row(214, "VAT 20%", "1.000,00"),
        *total_row(228, "Total", "6.000,00"),
    ]
    invoice = read_invoice(draw(tmp_path / "a.pdf", [page])).invoice
    assert invoice is not None
    line = invoice.lines[0]
    assert (line.quantity, line.unit_price, line.amount) == (1000, 5, 5000)
    assert invoice.total == 6000


@pytest.mark.parametrize(
    ("cells", "missing"),
    [
        # five thousand or five: nothing on the page settles it
        (("1.000", "5", "5.000"), "a consistent number format"),
        (("9" * 20, "250.00", "1,000.00"), "lines"),
        (("4,0,0", "250.00", "1,000.00"), "lines"),
    ],
)
def test_figures_that_cannot_be_trusted(
    tmp_path: Path, cells: tuple[str, str, str], missing: str
) -> None:
    quantity, price, amount = cells
    page = [
        *HEAD,
        *table_row(160, "TB-100", "Batten", quantity, price, amount),
        *total_row(228, "Total", amount),
    ]
    parsed = read_invoice(draw(tmp_path / "a.pdf", [page]))
    assert parsed.invoice is None
    assert missing in parsed.missing


def test_pages_that_give_nothing_to_read(tmp_path: Path) -> None:
    blank = read_invoice(draw(tmp_path / "blank.pdf", [[]]))
    long = read_invoice(draw(tmp_path / "long.pdf", [PLAIN] * 11))
    assert (blank.invoice, blank.text) == (None, "")
    assert (long.invoice, long.pages, long.doubts) == (None, 11, ["at most 10 pages"])


def test_a_file_that_cannot_be_opened_raises(tmp_path: Path) -> None:
    locked = draw(tmp_path / "locked.pdf", [PLAIN], password="secret")
    (tmp_path / "empty.pdf").write_bytes(b"")
    for path in (locked, tmp_path / "empty.pdf"):
        with pytest.raises(Exception, match=r".*"):
            read_invoice(path)


def test_boxes_for_finds_the_rows_of_an_invoice_read_elsewhere(tmp_path: Path) -> None:
    page = [
        *HEAD,
        *table_row(160, "", "Treated batten", "4", "250.00", "1,000.00"),
        (120, 171, "Ref. TB-100"),
        *table_row(190, "", "Fence post", "2", "10.00", "20.00"),
        (120, 201, "Ref. TB-200"),
        *total_row(240, "Total", "1,020.00"),
    ]
    path = draw(tmp_path / "a.pdf", [page])
    parsed = read_invoice(path)
    assert parsed.invoice is not None
    found = boxes_for(path, parsed.invoice)
    assert [b.line_no for b in found] == [1, 2]
    for mine, theirs in zip(found, parsed.line_boxes, strict=True):
        assert (mine.y0, mine.y1) == pytest.approx((theirs.y0, theirs.y1), abs=0.005)


@pytest.mark.parametrize(
    "margins",
    [
        pytest.param((100, 100), id="media box padded on all sides"),
        pytest.param((0, 300), id="media box taller than the page"),
    ],
)
def test_line_boxes_are_fractions_of_the_visible_page(
    tmp_path: Path, margins: tuple[int, int]
) -> None:
    across, down = margins
    plain = read_invoice(draw(tmp_path / "plain.pdf", [PLAIN]))

    def pad(canvas: Canvas) -> None:
        canvas.setCropBox((0, 0, 595, 842))
        canvas._pageSize = (595, 842)

    padded = draw(tmp_path / "padded.pdf", [PLAIN], pad)
    data = padded.read_bytes()
    media = b"/MediaBox [ 0 0 595 842 ]"
    assert media in data
    # the same length, so the offsets in the file stay right
    wider = b"/MediaBox[%d %d %d %d]" % (-across, -down, 595 + across, 842 + down)
    padded.write_bytes(data.replace(media, wider.ljust(len(media))))

    assert plain.invoice is not None
    for found in (read_invoice(padded).line_boxes, boxes_for(padded, plain.invoice)):
        [mine], [theirs] = found, plain.line_boxes
        assert (mine.x0, mine.y0, mine.x1, mine.y1) == pytest.approx(
            (theirs.x0, theirs.y0, theirs.x1, theirs.y1), abs=0.005
        )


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


def picture(canvas: Canvas) -> None:
    drawn = Image.new("RGB", (240, 40), "white")
    ImageDraw.Draw(drawn).text((4, 8), "Handling fee 40.00", fill="black")
    canvas.drawImage(ImageReader(drawn), 40, 560, width=240, height=40)


def form_field(canvas: Canvas) -> None:
    canvas.acroForm.textfield(name="total", value="900.00", x=470, y=610, width=80, height=14)


@pytest.mark.parametrize(
    ("add", "doubt"),
    [
        (picture, "figures that are all text, not pictures"),
        (form_field, "a page without form fields or annotations"),
    ],
)
def test_content_only_a_viewer_sees_is_doubted(
    tmp_path: Path, add: Callable[[Canvas], None], doubt: str
) -> None:
    parsed = read_invoice(draw(tmp_path / "a.pdf", [PLAIN], add))
    assert parsed.invoice is None
    assert doubt in parsed.doubts


def test_a_logo_above_the_table_is_fine(tmp_path: Path) -> None:
    def logo(canvas: Canvas) -> None:
        canvas.drawImage(ImageReader(Image.new("RGB", (60, 30), "navy")), 480, 790, 60, 30)

    parsed = read_invoice(draw(tmp_path / "a.pdf", [PLAIN], logo))
    assert parsed.invoice is not None and parsed.doubts == []


@pytest.mark.parametrize("label", ["Total to be paid", "Net payable", "Balance to pay"])
def test_a_second_amount_to_pay_is_not_taken_for_a_payment(tmp_path: Path, label: str) -> None:
    page = [*HEAD, *BATTENS, *total_row(200, "Total", "1,000.00")]
    page += [(250, 230, label), (-550, 230, "1,400.00")]
    parsed = read_invoice(draw(tmp_path / "a.pdf", [page]))
    assert parsed.invoice is None
    assert "a consistent total" in parsed.doubts


def test_money_already_received_is_left_out(tmp_path: Path) -> None:
    page = [*PLAIN, *total_row(250, "Amount paid", "500.00")]
    invoice = read_invoice(draw(tmp_path / "a.pdf", [page])).invoice
    assert invoice is not None and invoice.total == Decimal("1050.00")


@pytest.mark.parametrize(
    "footer",
    [
        "Late payment fee: USD 25.00",
        "Minimum order USD 250.00",
        "Your total saving this year: 12.50",
    ],
)
def test_an_informational_footer_does_not_block_the_invoice(tmp_path: Path, footer: str) -> None:
    parsed = read_invoice(draw(tmp_path / "a.pdf", [[*PLAIN, (40, 700, footer)]]))
    assert parsed.invoice is not None and parsed.doubts == []


def test_pale_thanks_and_a_slanted_watermark_are_harmless(tmp_path: Path) -> None:
    def decorate(canvas: Canvas) -> None:
        canvas.setFillGray(0.85)
        canvas.drawString(40, 100, "Thank you for your business")
        # a watermark that lets the print show through
        canvas.setFillGray(0.6)
        canvas.setFillAlpha(0.3)
        canvas.setFont("Helvetica-Bold", 60)
        canvas.translate(100, 500)
        canvas.rotate(30)
        canvas.drawString(0, 0, "ORIGINAL COPY")

    parsed = read_invoice(draw(tmp_path / "a.pdf", [PLAIN], decorate))
    assert parsed.invoice is not None and parsed.doubts == []
    assert "ORIGINAL" not in parsed.text
