from reportlab.lib.colors import HexColor, white
from reportlab.pdfgen.canvas import Canvas

from overbilling.datagen.pdfkit import (
    BUYER_ADDRESS,
    GREY,
    PAGE_HEIGHT,
    PAGE_WIDTH,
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
from overbilling.datagen.terms import goods_total
from overbilling.models import Invoice

BOLD = "Helvetica-Bold"


def banded(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#1f4e5f", "#7a3b2e", "#2f5d3a"])
    c.setFillColor(color)
    c.rect(0, PAGE_HEIGHT - 104, PAGE_WIDTH, 104, stroke=0, fill=1)
    text(c, 44, 796, inv.supplier_name, BOLD, 18, white)
    for i, row in enumerate(address(inv.supplier_name)):
        text(c, 44, 778 - i * 12, row, size=9, color=white)
    text(c, 551, 784, "INVOICE", BOLD, 24, white, "right")

    text(c, 44, 706, "Bill to", BOLD, 9, color)
    for i, row in enumerate(BUYER_ADDRESS):
        text(c, 44, 692 - i * 12.5, row)
    meta = [
        ("Invoice number", inv.invoice_number),
        ("Invoice date", f"{inv.invoice_date:%d %b %Y}"),
        ("Purchase order", inv.po_reference or "-"),
        ("Currency", inv.currency),
    ]
    for i, (label, value) in enumerate(meta):
        text(c, 370, 706 - i * 15, label, color=GREY)
        text(c, 551, 706 - i * 15, value, BOLD, align="right")

    y = 618.0
    c.setFillColor(HexColor("#eeeeee"))
    c.rect(44, y - 6, 507, 20, stroke=0, fill=1)
    text(c, 50, y, "Item code", BOLD, 8.5)
    text(c, 132, y, "Description", BOLD, 8.5)
    for x, label in ((376, "Qty"), (475, "Unit price"), (545, "Amount")):
        text(c, x, y, label, BOLD, 8.5, align="right")
    text(c, 386, y, "Unit", BOLD, 8.5)
    y -= 22
    for line in inv.lines:
        text(c, 50, y, line.sku or "")
        rows = wrap(line.description, 200)
        text(c, 376, y, number(line.quantity), align="right")
        text(c, 386, y, line.unit if is_goods(line) else "")
        text(c, 475, y, price(line.unit_price), align="right")
        text(c, 545, y, amount(line.amount), align="right")
        for row in rows:
            text(c, 132, y, row)
            y -= 12
        rule(c, 44, y + 3, 551)
        y -= 10

    y -= 8
    for label, figure in (
        ("Subtotal", inv.subtotal),
        (f"Tax ({percent(inv.tax_rate_percent)})", inv.tax),
    ):
        text(c, 376, y, label, color=GREY)
        text(c, 545, y, amount(figure), align="right")
        y -= 16
    rule(c, 370, y + 8, 551, color, 1.4)
    text(c, 376, y - 8, f"Total due ({inv.currency})", BOLD, 11)
    text(c, 545, y - 8, amount(inv.total), BOLD, 11, align="right")

    if inv.notes:
        text(c, 44, y - 44, "Notes", BOLD, 9, color)
        paragraph(c, 44, y - 58, inv.notes, 340)
    rule(c, 44, 66, 551)
    text(
        c, 44, 52, "Payment by bank transfer. Please quote the invoice number.", size=8, color=GREY
    )


def sidebar(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#33415c", "#5b3a5e", "#14532d"])
    c.setFillColor(HexColor("#f1f0ec"))
    c.rect(0, 0, 158, PAGE_HEIGHT, stroke=0, fill=1)
    c.setFillColor(color)
    c.rect(0, 0, 8, PAGE_HEIGHT, stroke=0, fill=1)
    c.circle(46, 786, 20, stroke=0, fill=1)
    text(c, 46, 781, initials(inv.supplier_name), BOLD, 13, white, "centre")
    y = paragraph(c, 24, 744, inv.supplier_name, 120, BOLD, 12, color, 15)
    for row in address(inv.supplier_name):
        y = paragraph(c, 24, y - 2, row, 122, size=8, color=GREY, leading=11)
    text(c, 24, 140, "Remittance", BOLD, 8, color)
    paragraph(
        c, 24, 127, "Send remittance advice with the document number.", 116, size=8, color=GREY
    )

    text(c, 182, 784, "Tax invoice", BOLD, 22, color)
    meta = [
        ("Document no.", inv.invoice_number),
        ("Issued", inv.invoice_date.isoformat()),
        ("Your order", inv.po_reference or "-"),
    ]
    for i, (label, value) in enumerate(meta):
        text(c, 182 + i * 130, 752, label, size=8, color=GREY)
        text(c, 182 + i * 130, 738, value, BOLD, 10)
    text(c, 182, 706, "Customer", size=8, color=GREY)
    text(c, 182, 693, ", ".join(BUYER_ADDRESS[:2]))
    text(c, 182, 681, ", ".join(BUYER_ADDRESS[2:]))

    y = 642.0
    text(c, 182, y, "Description", BOLD, 8.5)
    for x, label in ((430, "Quantity"), (494, "Rate"), (563, "Line total")):
        text(c, x, y, label, BOLD, 8.5, align="right")
    rule(c, 182, y - 6, 563, color, 1.2)
    y -= 22
    for line in (x for x in inv.lines if is_goods(x)):
        text(c, 430, y, f"{number(line.quantity)} {line.unit}", align="right")
        text(c, 494, y, price(line.unit_price), align="right")
        text(c, 563, y, amount(line.amount), align="right")
        y = paragraph(c, 182, y, line.description, 185, leading=11.5)
        text(c, 182, y, f"Ref. {line.sku}", size=7.5, color=GREY)
        rule(c, 182, y - 7, 563)
        y -= 22

    goods = goods_total(inv.lines)
    rows = [("Goods total", amount(goods))]
    rows += [(x.description, amount(x.amount)) for x in inv.lines if not is_goods(x)]
    rows += [
        ("Net amount", amount(inv.subtotal)),
        (f"Sales tax {percent(inv.tax_rate_percent)}", amount(inv.tax)),
    ]
    y -= 4
    for label, value in rows:
        text(c, 360, y, label)
        text(c, 563, y, value, align="right")
        y -= 16
    c.setFillColor(color)
    c.rect(354, y - 14, 215, 24, stroke=0, fill=1)
    text(c, 362, y - 6, f"Amount due {inv.currency}", BOLD, 10.5, white)
    text(c, 563, y - 6, amount(inv.total), BOLD, 10.5, white, "right")
    if inv.notes:
        text(c, 182, y - 48, "Message", BOLD, 9, color)
        paragraph(c, 182, y - 62, inv.notes, 370)


def letterhead(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#6b1d1d", "#1d3461", "#3d4a1f"])
    serif, serif_bold, italic = "Times-Roman", "Times-Bold", "Times-Italic"
    text(c, 297.5, 790, inv.supplier_name.upper(), serif_bold, 19, color, "centre")
    text(c, 297.5, 774, " | ".join(address(inv.supplier_name)), italic, 10, GREY, "centre")
    rule(c, 56, 762, 539, color, 2)
    rule(c, 56, 758, 539, color, 0.5)

    text(c, 56, 728, "Invoice", serif_bold, 16)
    for i, (label, value) in enumerate(
        [("No.", inv.invoice_number), ("Date", f"{inv.invoice_date:%m/%d/%Y}")]
    ):
        text(c, 56, 708 - i * 15, label, italic, 10, GREY)
        text(c, 96, 708 - i * 15, value, serif, 11)
    text(c, 370, 728, "Sold to", italic, 10, GREY)
    for i, row in enumerate(BUYER_ADDRESS):
        text(c, 370, 714 - i * 13, row, serif, 10.5)

    y = 640.0
    rule(c, 56, y + 13, 539, color, 0.8)
    for x, label, align in (
        (86, "Qty", "right"),
        (94, "UoM", "left"),
        (140, "Item code", "left"),
        (222, "Description", "left"),
        (466, "Price", "right"),
        (539, "Ext. amount", "right"),
    ):
        text(c, x, y, label, serif_bold, 10, align=align)
    rule(c, 56, y - 6, 539, color, 0.8)
    y -= 22
    for line in (x for x in inv.lines if is_goods(x)):
        text(c, 86, y, number(line.quantity), serif, 10, align="right")
        text(c, 94, y, line.unit, serif, 10)
        text(c, 140, y, line.sku or "", serif, 9)
        text(c, 466, y, price(line.unit_price), serif, 10, align="right")
        text(c, 539, y, amount(line.amount), serif, 10, align="right")
        y = paragraph(c, 222, y, line.description, 200, serif, 10, leading=12.5) - 7
    rule(c, 56, y + 8, 539)
    text(c, 56, y - 6, f"Order ref: {inv.po_reference or '-'}", italic, 10)
    y -= 30

    others = [x for x in inv.lines if not is_goods(x)]
    if others:
        text(c, 222, y, "Charges and adjustments", serif_bold, 10)
        y -= 15
        for line in others:
            text(c, 222, y, line.description, serif, 10)
            text(c, 539, y, amount(line.amount), serif, 10, align="right")
            y -= 14
        y -= 8
    for label, figure in (
        ("Subtotal", inv.subtotal),
        (f"Tax at {percent(inv.tax_rate_percent)}", inv.tax),
    ):
        text(c, 390, y, label, serif, 10.5)
        text(c, 539, y, amount(figure), serif, 10.5, align="right")
        y -= 15
    rule(c, 390, y + 8, 539, color, 0.8)
    text(c, 390, y - 7, f"Balance due ({inv.currency})", serif_bold, 11.5)
    text(c, 539, y - 7, amount(inv.total), serif_bold, 11.5, align="right")
    rule(c, 390, y - 13, 539, color, 0.8)
    rule(c, 390, y - 16, 539, color, 0.8)
    if inv.notes:
        text(c, 56, y - 52, "Remarks", italic, 10, GREY)
        paragraph(c, 56, y - 66, inv.notes, 440, serif, 10.5, leading=13)
    text(c, 297.5, 52, "Thank you for your business.", italic, 9, GREY, "centre")


def twopage(c: Canvas, inv: Invoice) -> None:
    color = accent(inv.supplier_name, ["#b4532a", "#155e75", "#4338a0"])
    mono = "Courier-Bold"

    def footer(page: int) -> None:
        rule(c, 48, 64, 547)
        text(c, 48, 50, f"{inv.supplier_name} - {inv.invoice_number}", size=8, color=GREY)
        text(c, 547, 50, f"Page {page} of 2", size=8, color=GREY, align="right")

    c.setFillColor(color)
    c.rect(48, 768, 34, 34, stroke=0, fill=1)
    c.setFillColor(white)
    c.rect(56, 776, 18, 18, stroke=0, fill=1)
    text(c, 92, 790, inv.supplier_name, BOLD, 15)
    text(c, 92, 774, ", ".join(address(inv.supplier_name)), size=8.5, color=GREY)
    text(c, 547, 784, "INVOICE", mono, 20, color, "right")

    boxes = [
        ("INVOICE NO", inv.invoice_number),
        ("DATE", f"{inv.invoice_date.day} {inv.invoice_date:%B %Y}"),
        ("PO NUMBER", inv.po_reference or "-"),
    ]
    for i, (label, value) in enumerate(boxes):
        x = 48 + i * 169
        c.setStrokeColor(color)
        c.setLineWidth(0.8)
        c.rect(x, 700, 161, 40, stroke=1, fill=0)
        text(c, x + 8, 727, label, mono, 7.5, color)
        text(c, x + 8, 709, value, BOLD, 11)
    text(c, 48, 672, "INVOICED TO", mono, 8, color)
    for i, row in enumerate(BUYER_ADDRESS):
        text(c, 48, 658 - i * 12, row)

    y = 582.0
    text(c, 48, y, "#", mono, 8.5)
    text(c, 72, y, "PRODUCT", mono, 8.5)
    for x, label in ((408, "QUANTITY"), (476, "UNIT COST"), (547, "TOTAL")):
        text(c, x, y, label, mono, 8.5, align="right")
    rule(c, 48, y - 7, 547, color, 1.5)
    y -= 24
    for line in inv.lines:
        text(c, 48, y, str(line.line_no), color=GREY)
        unit = f" {line.unit}" if is_goods(line) else ""
        text(c, 408, y, f"{number(line.quantity)}{unit}", align="right")
        text(c, 476, y, price(line.unit_price), align="right")
        text(c, 547, y, amount(line.amount), align="right")
        label = f"{line.sku}  {line.description}" if line.sku else line.description
        y = paragraph(c, 72, y, label, 270) - 3
        rule(c, 48, y + 6, 547)
        y -= 12
    text(c, 547, y - 8, "Totals and payment details overleaf", size=8, color=GREY, align="right")
    footer(1)
    c.showPage()

    text(c, 48, 790, f"Invoice {inv.invoice_number} - summary", BOLD, 13)
    rule(c, 48, 778, 547, color, 1.5)
    y = 750.0
    for label, figure in (
        ("Subtotal", inv.subtotal),
        (f"Tax ({percent(inv.tax_rate_percent)})", inv.tax),
        (f"Invoice total ({inv.currency})", inv.total),
    ):
        text(c, 300, y, label, BOLD if label.startswith("Invoice") else "Helvetica", 10.5)
        text(c, 547, y, amount(figure), BOLD, 10.5, align="right")
        rule(c, 300, y - 8, 547)
        y -= 24
    if inv.notes:
        text(c, 48, y - 24, "NOTES", mono, 8.5, color)
        y = paragraph(c, 48, y - 40, inv.notes, 440, size=10, leading=14)
    text(c, 48, y - 40, "PAYMENT", mono, 8.5, color)
    paragraph(
        c,
        48,
        y - 56,
        "Pay by bank transfer to the account on file for this supplier, quoting the invoice "
        "number. Changes to bank details are never notified by invoice.",
        440,
    )
    footer(2)


LAYOUTS = {
    "banded": banded,
    "sidebar": sidebar,
    "letterhead": letterhead,
    "twopage": twopage,
}
