from decimal import Decimal

from reportlab.lib.colors import HexColor, black, white
from reportlab.pdfgen.canvas import Canvas

from overbilling.datagen.pdfkit import (
    BUYER_ADDRESS,
    GREY,
    accent,
    address,
    amount,
    initials,
    is_goods,
    number,
    paragraph,
    percent,
    price,
    rule,
    text,
    wrap,
)
from overbilling.models import Invoice

BOLD = "Helvetica-Bold"


def bracketed(value: Decimal) -> str:
    return f"({amount(-value)})" if value < 0 else amount(value)


def ruled(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#0f3d3e", "#4a2c6d", "#7c2d12"])

    def box(x: float, y: float, w: float, h: float) -> None:
        c.setStrokeColor(color)
        c.setLineWidth(0.8)
        c.rect(x, y, w, h, stroke=1, fill=0)

    box(36, 708, 262, 96)
    y = paragraph(c, 46, 786, inv.supplier_name, 244, BOLD, 14, color, 17)
    for row in address(inv.supplier_name):
        text(c, 46, y - 2, row)
        y -= 12
    cells = [
        ("Doc. ref", inv.invoice_number),
        ("Tax point", f"{inv.invoice_date:%d.%m.%Y}"),
        ("Order no.", inv.po_reference or "-"),
        ("Money", inv.currency),
    ]
    for i, (label, value) in enumerate(cells):
        x, y = 306 + (i % 2) * 127, 732 - (i // 2) * 36
        box(x, y, 127, 36)
        text(c, x + 6, y + 25, label, size=7.5, color=GREY)
        text(c, x + 6, y + 9, value, BOLD, 10)
    text(c, 306, 782, "I N V O I C E", BOLD, 18, color)
    box(36, 630, 524, 60)
    text(c, 46, 680, "Account of", size=7.5, color=GREY)
    for i, row in enumerate(BUYER_ADDRESS):
        text(c, 46, 668 - i * 11, row)

    top = 620.0
    edges = [36, 116, 182, 246, 340, 560]
    c.setFillColor(color)
    c.rect(36, top - 20, 524, 20, stroke=0, fill=1)
    heads = ["Amount", "Quantity", "Price each", "Code", "Particulars"]
    for x, label in zip(edges, heads, strict=False):
        text(c, x + 6, top - 13, label, BOLD, 8.5, white)
    y = top - 34
    for line in inv.lines:
        unit = f" {line.unit}" if is_goods(line) else ""
        text(c, 110, y, bracketed(line.amount), align="right")
        text(c, 176, y, f"{number(line.quantity)}{unit}", align="right")
        text(c, 240, y, price(line.unit_price), align="right")
        text(c, 252, y, line.sku or "-")
        for row in wrap(line.description, 208):
            text(c, 346, y, row)
            y -= 11.5
        y -= 8
        rule(c, 36, y + 12, 560)
    bottom = y + 12
    c.setStrokeColor(color)
    for x in edges:
        c.line(x, bottom, x, top - 20)
    c.line(36, bottom, 560, bottom)

    rows = [
        ("Nett", inv.subtotal),
        (f"Tax {percent(inv.tax_rate_percent)}", inv.tax),
        (f"Payable {inv.currency}", inv.total),
    ]
    y = bottom - 30
    for label, figure in rows:
        box(36, y, 210, 22)
        text(c, 110, y + 7, bracketed(figure), BOLD, 10, align="right")
        text(c, 124, y + 7, label)
        y -= 22
    if inv.notes:
        text(c, 262, bottom - 18, "Memorandum", BOLD, 8.5, color)
        paragraph(c, 262, bottom - 32, inv.notes, 290)
    text(c, 36, 44, "E. & O.E. Accounts fall due as agreed.", size=7.5, color=GREY)


def statement(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#9a3412", "#1e40af", "#065f46"])
    text(c, 64, 790, inv.supplier_name, BOLD, 13)
    text(c, 64, 775, " / ".join(address(inv.supplier_name)), size=8.5, color=GREY)
    text(c, 531, 790, "Amount payable", size=9, color=GREY, align="right")
    text(c, 531, 764, f"{inv.currency} {amount(inv.total)}", BOLD, 23, color, "right")
    rule(c, 64, 744, 531, black, 1.6)
    dated = f"{inv.invoice_date:%b} {inv.invoice_date.day}, {inv.invoice_date.year}"
    strip = [
        ("Invoice reference", inv.invoice_number),
        ("Dated", dated),
        ("Purchase order", inv.po_reference or "-"),
        ("Raised to", BUYER_ADDRESS[0]),
    ]
    for x, (label, value) in zip((64, 184, 284, 396), strip, strict=True):
        text(c, x, 728, label.upper(), size=7, color=GREY)
        text(c, x, 715, value, BOLD, 9)
    rule(c, 64, 704, 531)

    y = 678.0
    for line in (x for x in inv.lines if is_goods(x)):
        text(c, 531, y, amount(line.amount), BOLD, 10, align="right")
        y = paragraph(c, 64, y, line.description, 360, BOLD, 10, leading=13)
        detail = (
            f"{line.sku}  \u00b7  {number(line.quantity)} {line.unit} "
            f"\u00d7 {price(line.unit_price)}"
        )
        text(c, 64, y, detail, size=8.5, color=GREY)
        rule(c, 64, y - 10, 531)
        y -= 30

    others = [x for x in inv.lines if not is_goods(x)]
    if others:
        text(c, 64, y, "Other items", BOLD, 9, color)
        y -= 17
        for line in others:
            text(c, 64, y, line.description, size=9.5)
            text(c, 531, y, amount(line.amount), size=9.5, align="right")
            y -= 15
        rule(c, 64, y + 5, 531)
        y -= 12
    for label, figure in (
        ("Before tax", inv.subtotal),
        (f"Tax, {percent(inv.tax_rate_percent)}", inv.tax),
        ("Payable", inv.total),
    ):
        weight = BOLD if label == "Payable" else "Helvetica"
        text(c, 360, y, label, weight, 10)
        text(c, 531, y, amount(figure), weight, 10, align="right")
        y -= 16
    if inv.notes:
        c.setFillColor(HexColor("#f4f4f2"))
        rows = wrap(inv.notes, 440)
        height = 30 + 12 * len(rows)
        c.rect(64, y - 26 - height, 467, height, stroke=0, fill=1)
        text(c, 76, y - 42, "From the supplier", BOLD, 8, color)
        paragraph(c, 76, y - 56, inv.notes, 440)
    rule(c, 64, 70, 531)
    text(c, 64, 56, "Please pay the amount shown to the usual account.", size=8, color=GREY)


def slip(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#374151", "#6b2147", "#1e4d6b"])
    mono, bold = "Courier", "Courier-Bold"
    left, right = 112.0, 483.0

    def dashes(y: float) -> None:
        c.setDash(2, 2)
        rule(c, left, y, right, GREY)
        c.setDash()

    c.setFillColor(color)
    c.rect(left, 794, right - left, 10, stroke=0, fill=1)
    c.setStrokeColor(color)
    c.setLineWidth(1.5)
    c.circle(297.5, 768, 16, stroke=1, fill=0)
    text(c, 297.5, 764, initials(inv.supplier_name), bold, 11, color, "centre")
    text(c, 297.5, 734, inv.supplier_name.upper(), bold, 12.5, align="centre")
    for i, row in enumerate(address(inv.supplier_name)):
        text(c, 297.5, 720 - i * 11, row, mono, 8.5, GREY, "centre")
    dashes(696)
    meta = [
        ("INVOICE", inv.invoice_number),
        ("DATE", f"{inv.invoice_date:%d-%b-%Y}"),
        ("CUST PO", inv.po_reference or "-"),
        ("SOLD TO", BUYER_ADDRESS[0]),
    ]
    y = 680.0
    for label, value in meta:
        text(c, left, y, f"{label:.<12}", mono, 9.5)
        text(c, right, y, value, bold, 9.5, align="right")
        y -= 14
    dashes(y + 4)
    y -= 16

    for line in inv.lines:
        head = f"{line.line_no:02d}  {line.sku or 'CHARGE'}"
        if line.kind == "discount":
            head = f"{line.line_no:02d}  REDUCTION"
        text(c, left, y, head, bold, 9.5)
        y = paragraph(c, left + 24, y - 12, line.description, 345, mono, 9, leading=11)
        unit = f" {line.unit}" if is_goods(line) else ""
        working = f"{number(line.quantity)}{unit} @ {price(line.unit_price)}"
        text(c, left + 24, y, working, mono, 9, GREY)
        text(c, right, y, amount(line.amount), mono, 10, align="right")
        y -= 20
    dashes(y + 8)
    y -= 10
    for label, figure in (
        ("SUB-TOTAL", inv.subtotal),
        (f"SALES TAX {percent(inv.tax_rate_percent)}", inv.tax),
    ):
        text(c, left, y, label, mono, 10)
        text(c, right, y, amount(figure), mono, 10, align="right")
        y -= 15
    text(c, left, y - 6, f"TOTAL {inv.currency}", bold, 13, color)
    text(c, right, y - 6, amount(inv.total), bold, 13, color, "right")
    dashes(y - 20)
    y -= 40
    if inv.notes:
        text(c, left, y, "NOTE:", bold, 9)
        y = paragraph(c, left, y - 13, inv.notes, right - left, mono, 9, leading=11) - 10
    text(c, 297.5, y - 8, "* PLEASE RETAIN FOR YOUR RECORDS *", mono, 8.5, GREY, "centre")


LAYOUTS = {"ruled": ruled, "statement": statement, "slip": slip}
