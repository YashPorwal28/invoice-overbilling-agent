"""Drawing helpers shared by the invoice layouts."""

import hashlib
from decimal import Decimal

from reportlab.lib.colors import Color, HexColor, black
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

from overbilling.datagen.contracts import BUYER
from overbilling.models import InvoiceLine

PAGE_WIDTH, PAGE_HEIGHT = 595.0, 842.0
BUYER_ADDRESS = [BUYER, "Accounts Payable", "40 Kiln Yard", "Wilmington, DE 19801"]
GREY = HexColor("#6b6b6b")
RULE = HexColor("#c9c9c9")

_STREETS = ["Tanner", "Cooper", "Foundry", "Orchard", "Quarry", "Mill", "Harbour", "Saddler"]
_TOWNS = ["Elmsford, NY", "Brookhaven, PA", "Stanwick, NJ", "Ashcombe, OH", "Norbury, MD"]


def _seed(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:4])


def address(supplier_name: str) -> list[str]:
    n = _seed(supplier_name)
    return [
        f"{n % 180 + 3} {_STREETS[n % len(_STREETS)]} Road",
        f"{_TOWNS[n // 7 % len(_TOWNS)]} {10000 + n % 8900:05d}",
    ]


def accent(supplier_name: str, palette: list[str]) -> Color:
    return HexColor(palette[_seed(supplier_name) % len(palette)])


def initials(supplier_name: str) -> str:
    words = [w for w in supplier_name.split() if w[0].isalpha()]
    return "".join(w[0] for w in words[:2]).upper()


def amount(value: Decimal) -> str:
    return f"{value:,.2f}"


def price(value: Decimal) -> str:
    places = max(2, -int(value.normalize().as_tuple().exponent))
    return f"{value:,.{places}f}"


def number(value: Decimal) -> str:
    return f"{value:,}"


def text(
    c: Canvas,
    x: float,
    y: float,
    value: str,
    font: str = "Helvetica",
    size: float = 9,
    color: Color = black,
    align: str = "left",
) -> None:
    c.setFont(font, size)
    c.setFillColor(color)
    if align == "right":
        c.drawRightString(x, y, value)
    elif align == "centre":
        c.drawCentredString(x, y, value)
    else:
        c.drawString(x, y, value)


def wrap(value: str, width: float, font: str = "Helvetica", size: float = 9) -> list[str]:
    return [line for part in value.split("\n") for line in simpleSplit(part, font, size, width)]


def paragraph(
    c: Canvas,
    x: float,
    y: float,
    value: str,
    width: float,
    font: str = "Helvetica",
    size: float = 9,
    color: Color = black,
    leading: float = 12,
) -> float:
    """Draw wrapped text and return the baseline below it."""
    for line in wrap(value, width, font, size):
        text(c, x, y, line, font, size, color)
        y -= leading
    return y


def rule(
    c: Canvas, x0: float, y: float, x1: float, color: Color = RULE, width: float = 0.6
) -> None:
    c.setStrokeColor(color)
    c.setLineWidth(width)
    c.line(x0, y, x1, y)


def percent(value: Decimal) -> str:
    return f"{value.normalize():f}%"


def is_goods(line: InvoiceLine) -> bool:
    return line.kind == "goods"
