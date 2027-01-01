"""Reads a supplier invoice from the text layer of its PDF.

The PDF comes from outside, so everything taken from it is data and every pattern here
is free of nested repetition.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

import pdfplumber
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageStat
from pydantic import Field

from overbilling.models import Invoice, InvoiceLine, LineKind, Strict
from overbilling.pdfium import LOCK as pdfium_lock


class LineBox(Strict):
    """Where a line sits, as fractions of the page measured from its top left corner."""

    line_no: int
    page: int
    x0: float
    y0: float
    x1: float
    y1: float


class ParsedInvoice(Strict):
    invoice: Invoice | None
    missing: list[str]
    totals_agree: bool
    line_boxes: list[LineBox]
    text: str
    pages: int
    # why the file cannot be taken at face value; no other reading of it should be accepted
    doubts: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float


@dataclass
class Row:
    """Words sharing one baseline."""

    page: int
    words: list[Word]

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> float:
        return max(w.bottom for w in self.words)

    @property
    def size(self) -> float:
        return max(w.size for w in self.words)

    def cells(self) -> list[Word]:
        """Runs of words separated by no more than ordinary spacing."""
        cells: list[list[Word]] = []
        for word in self.words:
            if cells and word.x0 - cells[-1][-1].x1 <= 1.2 * word.size:
                cells[-1].append(word)
            else:
                cells.append([word])
        return [_merge(cell) for cell in cells]


def _merge(words: list[Word]) -> Word:
    return Word(
        " ".join(w.text for w in words),
        min(w.x0 for w in words),
        max(w.x1 for w in words),
        min(w.top for w in words),
        max(w.bottom for w in words),
        max(w.size for w in words),
    )


@dataclass
class Page:
    width: float
    height: float
    rows: list[Row]
    images: list["Box"]
    visible: "Box"


def _rows(number: int, words: list[Word]) -> list[Row]:
    rows: list[Row] = []
    for word in sorted(words, key=lambda w: ((w.top + w.bottom) / 2, w.x0)):
        middle = (word.top + word.bottom) / 2
        if rows:
            last = rows[-1].words[-1]
            if abs(middle - (last.top + last.bottom) / 2) <= 0.35 * min(word.size, last.size):
                rows[-1].words.append(word)
                continue
        rows.append(Row(number, [word]))
    for row in rows:
        row.words.sort(key=lambda w: w.x0)
    return rows


# --- What a person can see -------------------------------------------------

MAX_PAGES = 10
SMALLEST_TYPE = 4.0
FAINTEST_CONTRAST = 48  # grey levels between a glyph and its background
# hidden or slanted text is harmless unless it could be read as a figure or a total
MATTERS = re.compile(r"\d|total|\bdue\b|payable|balance|\bowe\b", re.IGNORECASE)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")

Box = tuple[float, float, float, float]  # x0, top, x1, bottom


def _render(pdf: Path) -> list[tuple[Image.Image, float, list[Box]]]:
    """Each page as a greyscale picture, its scale, and where text is set not to be drawn."""
    rendered = []
    with pdfium_lock:
        document = pdfium.PdfDocument(pdf)
        try:
            for page in document:
                width, height = page.get_size()
                scale = min(2.0, 2000 / max(width, height, 1))
                unpainted = []
                for item in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT]):
                    mode = pdfium_c.FPDFTextObj_GetTextRenderMode(item.raw)
                    if mode == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE:
                        left, bottom, right, top = item.get_bounds()
                        unpainted.append((left, height - top, right, height - bottom))
                picture = page.render(scale=scale).to_pil().convert("L")
                rendered.append((picture, scale, unpainted))
        finally:
            document.close()
    return rendered


def _is_white(colour: Any) -> bool:
    if not isinstance(colour, tuple | list) or not all(isinstance(c, int | float) for c in colour):
        return False
    if len(colour) == 4:  # CMYK
        return all(c <= 0.05 for c in colour)
    return len(colour) > 0 and all(c >= 0.95 for c in colour)


def _visible(
    char: dict[str, Any], crop: Box, picture: Image.Image, scale: float, unpainted: list[Box]
) -> bool:
    x = (char["x0"] + char["x1"]) / 2
    y = (char["top"] + char["bottom"]) / 2
    if not (crop[0] <= x <= crop[2] and crop[1] <= y <= crop[3]):
        return False
    if char["size"] < SMALLEST_TYPE:
        return False
    if any(a <= x <= c and b <= y <= d for a, b, c, d in unpainted):
        return False
    box = (
        int((char["x0"] - crop[0]) * scale),
        int((char["top"] - crop[1]) * scale),
        int((char["x1"] - crop[0]) * scale) + 1,
        int((char["bottom"] - crop[1]) * scale) + 1,
    )
    patch = picture.crop(box)
    darkest, lightest = cast(tuple[int, int], patch.getextrema())
    if lightest - darkest < FAINTEST_CONTRAST:
        return False
    # white type on white paper can still sit across a ruled line
    return not (_is_white(char["non_stroking_color"]) and ImageStat.Stat(patch).median[0] > 235)


def _overprinted(chars: list[dict[str, Any]]) -> bool:
    """Different characters printed on top of each other."""
    ordered = sorted(chars, key=lambda c: (round(c["top"]), c["x0"]))
    return any(
        a["text"] != b["text"]
        and abs(a["top"] - b["top"]) < 0.5 * a["size"]
        and min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
        > 0.6 * min(a["x1"] - a["x0"], b["x1"] - b["x0"])
        for a, b in pairwise(ordered)
    )


def _slanted(char: dict[str, Any]) -> bool:
    """Set at an angle, as watermarks are. Quarter turns are not."""
    a, b = char["matrix"][:2]
    return bool(abs(a) > 0.1 and abs(b) > 0.1)


def _text_of(chars: list[dict[str, Any]]) -> str:
    return "".join(c["text"] for c in sorted(chars, key=lambda c: (round(c["top"]), c["x0"])))


def _keep(obj: dict[str, Any], *, dropped: set[int]) -> bool:
    if obj["object_type"] != "char":
        return True
    return id(obj) not in dropped and not CONTROL.fullmatch(obj["text"])


def _load(pdf: Path) -> tuple[list[Page], str, int, list[str]]:
    """Pages of visible words, their text, the page count and any doubts about the file."""
    pages: list[Page] = []
    texts: list[str] = []
    doubts: set[str] = set()
    images: dict[int, list[Box]] = {}
    with pdfplumber.open(pdf) as document:
        count = len(document.pages)
        if count > MAX_PAGES:
            return [], "", count, [f"at most {MAX_PAGES} pages"]
        for number, (page, seen) in enumerate(
            zip(document.pages, _render(pdf), strict=True), start=1
        ):
            crop = page.cropbox
            hidden: list[dict[str, Any]] = []
            slanted: list[dict[str, Any]] = []
            shown: list[dict[str, Any]] = []
            for char in page.chars:
                if not char["text"].strip() or CONTROL.fullmatch(char["text"]):
                    continue
                if _slanted(char):
                    slanted.append(char)
                elif _visible(char, crop, *seen):
                    shown.append(char)
                else:
                    hidden.append(char)
            if MATTERS.search(_text_of(hidden)) or MATTERS.search(_text_of(slanted)):
                doubts.add("only visible text")
            if _overprinted(shown):
                doubts.add("text that is not printed over other text")
            # a form field or note shows a viewer something the page text does not hold
            if any(a["data"]["Subtype"].name not in ("Link", "Popup") for a in page.annots):
                doubts.add("a page without form fields or annotations")
            images[number] = [
                (i["x0"], i["top"], i["x1"], i["bottom"])
                for i in page.images
                if i["width"] > 6 and i["height"] > 6
            ]
            dropped = {id(c) for c in [*hidden, *slanted]}
            kept = page.filter(partial(_keep, dropped=dropped))
            words = [
                Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"], w["size"])
                for w in kept.extract_words(extra_attrs=["size"])
                if w["upright"]
            ]
            # a viewer shows the crop box, as far as it lies on the media box
            visible = (
                max(crop[0], page.bbox[0]),
                max(crop[1], page.bbox[1]),
                min(crop[2], page.bbox[2]),
                min(crop[3], page.bbox[3]),
            )
            rows = _rows(number, words)
            pages.append(Page(page.width, page.height, rows, images[number], visible))
            texts.append(kept.extract_text() or "")
    text = "\n".join(texts)
    if "(cid:" in text:
        doubts.add("characters that can be decoded")
    return pages, text, count, sorted(doubts)


# --- Values ----------------------------------------------------------------

CURRENCY_MARK = re.compile(r"[$£€]|\b(?:USD|GBP|EUR|CAD|AUD)\b")
NUMBER_STYLES = {  # by decimal mark
    ".": re.compile(r"\d+(\.\d+)?|\d{1,3}(,\d{3})+(\.\d+)?"),
    ",": re.compile(r"\d+(,\d+)?|\d{1,3}(\.\d{3})+(,\d+)?"),
}
EITHER_CONTINENTAL = re.compile(r"\d{1,3}(\.\d{3})+,\d+|\d+,\d{1,2}|0,\d+")
# the forms that can only be read one way
TELLS = {
    ".": re.compile(r"\d{1,3}(,\d{3})+\.\d+|\d+\.(\d{1,2}|\d{4,})|0\.\d+|\d{1,3}(,\d{3}){2,}"),
    ",": re.compile(r"\d{1,3}(\.\d{3})+,\d+|\d+,(\d{1,2}|\d{4,})|0,\d+|\d{1,3}(\.\d{3}){2,}"),
}
LOOKS_NUMERIC = re.compile(r"[-(]?[$£€]?-?\d[\d.,']*[-)]?")


def _bare(text: str) -> tuple[str, bool]:
    """The digits and separators of a figure, and whether it is negative."""
    body = CURRENCY_MARK.sub("", text).strip().replace("\u2212", "-")
    negative = False
    if body.startswith("(") and body.endswith(")"):
        negative, body = True, body[1:-1]
    elif body.endswith("CR"):
        negative, body = True, body[:-2]
    body = body.strip()
    if body.startswith("-") or body.endswith("-"):
        negative, body = True, body.strip("-")
    return body.strip().replace("'", ""), negative


def parse_number(text: str, mark: str | None = None) -> Decimal | None:
    """A quantity or amount in any of the usual styles.

    mark is the document's decimal mark. Without it "1.000" is read as one.
    """
    if len(text) > 24:
        return None
    body, negative = _bare(text)
    if mark is None:
        mark = "." if NUMBER_STYLES["."].fullmatch(body) else ","
        if mark == "," and not EITHER_CONTINENTAL.fullmatch(body):
            return None
    if not NUMBER_STYLES[mark].fullmatch(body):
        return None
    thousands = "," if mark == "." else "."
    whole, _, fraction = body.replace(thousands, "").partition(mark)
    if len(whole) > 12 or len(fraction) > 6:
        return None
    value = Decimal(f"{whole}.{fraction}" if fraction else whole)
    return -value if negative else value


def _decimal_marks(pages: list[Page]) -> list[str]:
    """The styles the document's figures allow: one if they settle it, otherwise both."""
    figures = [_bare(w.text)[0] for page in pages for row in page.rows for w in row.words]
    told = [mark for mark, tell in TELLS.items() if any(tell.fullmatch(f) for f in figures)]
    return told if len(told) == 1 else [".", ","]


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
ISO_DATE = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[ -]([A-Za-z]{3,9})\.?,?[ -](\d{4}|\d{2})\b")
MONTH_DAY = re.compile(r"\b([A-Za-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})\b")
NUMERIC_DATE = re.compile(r"\b(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})\b")


def _date(year: int, month: int, day: int) -> date | None:
    year += 2000 if year < 100 else 0
    if not (1 <= month <= 12 and 1990 <= year <= 2100):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month(name: str) -> int:
    prefix = name[:3].lower()
    return MONTHS.index(prefix) + 1 if prefix in MONTHS else 0


def parse_date(text: str, day_first: bool = False) -> date | None:
    """day_first settles dates such as 03/04/2026 that read either way."""
    if m := ISO_DATE.search(text):
        return _date(int(m[1]), int(m[2]), int(m[3]))
    if m := DAY_MONTH.search(text):
        return _date(int(m[3]), _month(m[2]), int(m[1]))
    if m := MONTH_DAY.search(text):
        return _date(int(m[3]), _month(m[1]), int(m[2]))
    if m := NUMERIC_DATE.search(text):
        first, second, year = int(m[1]), int(m[3]), int(m[4])
        if first > 12 or (second <= 12 and (day_first or m[2] == ".")):
            return _date(year, second, first)
        return _date(year, first, second)
    return None


# --- Line table ------------------------------------------------------------

HEADINGS = {
    "description": [
        "description",
        "item description",
        "description of goods",
        "description of services",
        "goods description",
        "product",
        "product description",
        "product / service",
        "goods / services",
        "details",
        "particulars",
        "service",
        "services",
        "goods",
        "article",
        "activity",
        "narrative",
    ],
    "item": ["item", "items"],
    "sku": [
        "item code",
        "item no",
        "item number",
        "item ref",
        "code",
        "sku",
        "part no",
        "part number",
        "part",
        "product code",
        "stock code",
        "article no",
        "catalogue no",
        "catalog no",
        "material",
        "ref",
        "reference",
        "our ref",
    ],
    "qty": [
        "qty",
        "quantity",
        "qnty",
        "units",
        "count",
        "hours",
        "qty billed",
        "billed qty",
        "qty shipped",
        "no of units",
        "volume",
    ],
    "unit": ["unit", "uom", "u/m", "measure", "unit of measure", "per"],
    "price": [
        "unit price",
        "unit cost",
        "unit rate",
        "rate",
        "price",
        "price each",
        "price per unit",
        "unit amount",
        "price/unit",
        "u/price",
        "cost",
        "each",
        "net price",
    ],
    "amount": [
        "amount",
        "total",
        "line total",
        "line amount",
        "line value",
        "ext amount",
        "ext price",
        "extended",
        "extended price",
        "extended amount",
        "extension",
        "net",
        "net amount",
        "net value",
        "value",
        "total price",
        "charge",
        "sum",
    ],
    "line": ["#", "no", "line", "line no", "ln", "pos"],
    "tax": ["tax", "vat", "gst", "tax rate", "vat %", "vat rate"],
    "disc": ["disc", "discount", "disc %"],
}
ROLE_OF = {phrase: role for role, phrases in HEADINGS.items() for phrase in phrases}
NUMERIC_ROLES = ("line", "qty", "price", "amount", "tax", "disc")


@dataclass
class Column:
    role: str
    x0: float
    x1: float


def _label(text: str) -> str:
    """A heading or label reduced to bare words: no currency, percentage or punctuation."""
    text = re.sub(r"\([^()]{0,20}\)", " ", text)
    text = CURRENCY_MARK.sub(" ", text)
    text = re.sub(r"\d{1,3}(\.\d{1,4})?\s?%", " ", text)
    text = text.replace(".", " ").replace(":", " ")
    return " ".join(text.lower().split())


def _columns(cells: list[Word]) -> list[Column]:
    """The table's columns if these words are its header row, else nothing."""
    if any(parse_number(w.text) is not None for w in cells):
        return []
    columns: list[Column] = []
    unknown = 0
    start = 0
    while start < len(cells):
        for end in range(min(start + 4, len(cells)), start, -1):
            run = cells[start:end]
            if any(b.x0 - a.x1 > 1.2 * a.size for a, b in pairwise(run)):
                continue
            phrase = _label(" ".join(w.text for w in run))
            role = ROLE_OF.get(phrase)
            if role:
                columns.append(Column(role, run[0].x0, run[-1].x1))
                start = end
                break
        else:
            unknown += bool(_label(cells[start].text))
            start += 1
    if unknown > 1:
        return []

    described = any(c.role == "description" for c in columns)
    for column in columns:
        if column.role == "item":
            column.role = "sku" if described else "description"
    roles = [c.role for c in columns]
    has_money = "amount" in roles or ("qty" in roles and "price" in roles)
    if not has_money or not ({"description", "sku"} & set(roles)):
        return []
    amounts = [c for c in columns if c.role == "amount"]
    if len(amounts) > 1:
        # beside a tax column the first amount is net; otherwise the last is the line total
        keep = amounts[0] if "tax" in roles else amounts[-1]
        for column in amounts:
            if column is not keep:
                column.role = "other"
    return columns


def _stacked(upper: Row, lower: Row) -> list[Word]:
    """Words of a two-line header, joined where one sits above the other."""
    groups: list[list[Word]] = []
    for word in sorted([*upper.words, *lower.words], key=lambda w: w.x0):
        if groups and word.x0 < max(w.x1 for w in groups[-1]):
            groups[-1].append(word)
        else:
            groups.append([word])
    return [_merge(sorted(group, key=lambda w: (w.top, w.x0))) for group in groups]


def _header_at(rows: list[Row], index: int) -> tuple[list[Column], int]:
    """Columns and the number of rows the header takes, or ([], 0)."""
    row = rows[index]
    if index + 1 < len(rows) and rows[index + 1].top - row.bottom < 0.5 * row.size:
        below = rows[index + 1]
        stacked = _columns(_stacked(row, below))
        if len(stacked) > len(_columns(row.words)):
            return stacked, 2
    single = _columns(row.words)
    return (single, 1) if single else ([], 0)


TOTAL_LABELS = [
    # (kind, rank among grand totals, pattern)
    ("subtotal", 0, r"(goods |net )?sub[ -]?total( (ex|excl|excluding|before) (tax|vat|gst))?"),
    ("subtotal", 0, r"(total goods|goods total|net goods|goods value|total for goods)"),
    ("subtotal", 0, r"(net|net amount|net total|total net|taxable amount|taxable value)"),
    ("subtotal", 0, r"total (ex|excl|excluding|before) (tax|vat|gst)"),
    ("total", 3, r"(invoice total|grand total|total invoice( value| amount)?)"),
    ("total", 3, r"total (incl|inc|including) (tax|vat|gst)"),
    ("total", 2, r"(total|total amount|total value)"),
    ("total", 1, r"(total due|amount due|balance due|total payable|amount payable|to pay)"),
    ("total", 1, r"(total amount due|balance|please pay)"),
    ("total", 1, r"(total to be paid|total now payable|total outstanding|amount outstanding)"),
    ("total", 1, r"(amount now due|amount to pay|balance to pay|net payable|payable|you owe)"),
    ("total", 1, r"(outstanding( balance)?|settlement amount|final total|revised total)"),
    ("tax", 0, r"(sales |total )?(tax|vat|gst)( total| amount)?( at| @)?"),
]
# payments already made and running figures repeated from another page
NOT_A_CHARGE = re.compile(
    r"\b(?:amount|deposit|already|less) paid\b|^paid\b|\bpaid (?:on|by|in advance|to date)\b"
    r"|\bpayments? (?:received|made|to date)\b|\bless payments?\b|previous balance"
    r"|(?:brought|carried) forward|\b[bc]/f\b|you saved",
    re.IGNORECASE,
)
# amounts quoted to inform, which this invoice does not charge
INFORMATION = re.compile(
    r"\blate[- ](?:payment )?(?:fees?|charges?|interest)\b|\bminimum order\b|\bsav(?:ing|ed)\b"
    r"|\bcredit limit\b",
    re.IGNORECASE,
)
FEE_WORDS = re.compile(
    r"\b(freight|shipping|delivery|carriage|haulage|postage|surcharge|fees?|charges?|levy|deposit|"
    r"handling|administration|admin|insurance|packing|packaging charge|call[- ]?out|"
    r"environmental|pallet|transport|courier|expedite|setup|installation)\b",
    re.IGNORECASE,
)
DISCOUNT_WORDS = re.compile(r"\b(discount|rebate|less)\b", re.IGNORECASE)
TABLE_HEADING = re.compile(
    r"(other |additional )?(charges?|fees|surcharges|adjustments|discounts)"
    r"( and (adjustments|charges|discounts))?"
)
END_OF_TABLE = re.compile(
    r"(notes?|message|remarks|comments|memo|payment( details| terms)?|remittance|bank details)"
)
CODE = r"[A-Z0-9]+(?:-[A-Z0-9]+)+"
MARKED_CODE = re.compile(
    r"\(?\b(?:Ref|SKU|Code|Item code|Item no|Item|Part no|Part)\b[.:#]?\s*"
    r"([A-Z0-9][A-Z0-9/-]{2,30})\b\)?"
)
BRACKETED_CODE = re.compile(rf"[\[(]({CODE})[\])]")
LEADING_CODE = re.compile(rf"^({CODE})(?:\s+|$)[-:|]?\s*")
UNIT_WORD = re.compile(r"[A-Za-z][A-Za-z./]{0,11}")


def _total_label(text: str) -> tuple[str, int] | None:
    label = _label(text)
    for kind, rank, pattern in TOTAL_LABELS:
        if re.fullmatch(pattern, label):
            return kind, rank
    return None


@dataclass
class Draft:
    """A line being assembled from one or more rows."""

    rows: list[Row]
    description: list[str] = field(default_factory=list)
    sku: list[str] = field(default_factory=list)
    unit: str | None = None
    numbers: dict[str, Decimal] = field(default_factory=dict)
    words: list[Word] = field(default_factory=list)
    garbled: bool = False  # a figure that does not fit the document's number style


def _column_for_number(word: Word, columns: list[Column]) -> Column | None:
    def distance(column: Column) -> float:
        return min(
            abs(word.x1 - column.x1),
            abs(word.x0 - column.x0),
            abs(word.x0 + word.x1 - column.x0 - column.x1) / 2,
        )

    near = [
        c
        for c in columns
        if c.role in NUMERIC_ROLES and word.x1 >= c.x0 - 12 and word.x0 <= c.x1 + 12
    ]
    return min(near, key=distance, default=None)


def _read_row(row: Row, columns: list[Column], mark: str) -> Draft:
    """The row's words sorted into the columns. Words left of the table are not part of it."""
    ordered = sorted(columns, key=lambda c: c.x0)
    left = ordered[0].x0 - 40
    draft = Draft(rows=[row])
    quantity_end: float | None = None
    for word in row.words:
        if word.x0 < left:
            continue
        numeric = LOOKS_NUMERIC.fullmatch(word.text) is not None
        number = parse_number(word.text, mark)
        column = _column_for_number(word, ordered) if numeric or number is not None else None
        if column is not None and number is None and column.role in ("qty", "price", "amount"):
            draft.garbled = True
        if number is not None and column is not None:
            draft.words.append(word)
            draft.numbers.setdefault(column.role, number)
            if column.role == "qty":
                quantity_end = word.x1
            continue
        if CURRENCY_MARK.fullmatch(word.text):
            continue
        under = next((c for c in reversed(ordered) if c.x0 - 10 <= word.x0), ordered[0])
        after_quantity = quantity_end is not None and word.x0 - quantity_end <= word.size
        if (after_quantity or under.role in ("qty", "unit")) and UNIT_WORD.fullmatch(word.text):
            draft.unit = word.text
        elif under.role == "sku":
            draft.sku.append(word.text)
        elif under.role in ("description", "line"):
            draft.description.append(word.text)
        else:
            continue
        draft.words.append(word)
    return draft


def _sku_from_description(description: str) -> tuple[str | None, str]:
    for pattern in (MARKED_CODE, BRACKETED_CODE, LEADING_CODE):
        match = pattern.search(description)
        if not match:
            continue
        code = match[1]
        has_digit = any(c.isdigit() for c in code)
        # a lone hyphenated word such as USB-C is part of the name, not a stock code
        if pattern is LEADING_CODE and not (has_digit or code.count("-") >= 2):
            continue
        if not (has_digit or "-" in code):
            continue
        rest = f"{description[: match.start()]} {description[match.end() :]}"
        return code, " ".join(rest.split())
    return None, description


def _identify(draft: Draft) -> tuple[str | None, str]:
    description = " ".join(draft.description)
    sku = " ".join(draft.sku).removeprefix("Ref. ").removeprefix("Ref ") or None
    return (sku, description) if sku else _sku_from_description(description)


def _to_line(draft: Draft, line_no: int, coded: bool) -> InvoiceLine | None:
    """coded says the invoice gives stock codes, so a line without one is a charge."""
    sku, description = _identify(draft)
    quantity = draft.numbers.get("qty")
    price = draft.numbers.get("price")
    amount = draft.numbers.get("amount")
    if amount is None or draft.garbled:
        return None
    # assuming a quantity of one is only safe when the figures bear it out
    if quantity is None and price is not None and price != amount:
        return None
    if quantity is None:
        quantity = Decimal(1)
    if price is None:
        price = amount / quantity if quantity else amount
    kind = LineKind.GOODS
    if amount < 0 or (sku is None and DISCOUNT_WORDS.search(description)):
        kind = LineKind.DISCOUNT
    elif sku is None and (coded or FEE_WORDS.search(description)):
        kind = LineKind.FEE
    return InvoiceLine(
        line_no=line_no,
        kind=kind,
        sku=sku,
        description=description or sku or "",
        quantity=quantity,
        unit=draft.unit or "each",
        unit_price=price,
        amount=amount,
    )


@dataclass
class Summary:
    """One row of the totals block that is not itself a total."""

    label: str
    value: Decimal
    row: Row
    words: list[Word]


@dataclass
class Table:
    drafts: list[Draft] = field(default_factory=list)
    subtotal: Decimal | None = None
    adjustments: list[Summary] = field(default_factory=list)  # after the last subtotal
    all_adjustments: list[Summary] = field(default_factory=list)
    tax: Decimal | None = None
    tax_rate: Decimal | None = None
    payable: list[tuple[int, Decimal]] = field(default_factory=list)  # (rank, amount)
    unreadable_rows: bool = False
    used: set[Word] = field(default_factory=set)
    areas: dict[int, Box] = field(default_factory=dict)  # page -> where its table starts


def _is_furniture(row: Row, page: Page) -> bool:
    """Running footers and page numbers."""
    text = " ".join(w.text for w in row.words)
    return row.top > page.height * 0.92 and bool(re.search(r"(?i)\bpage \d+\b|^\d+$", text))


def _summary_value(row: Row, mark: str) -> tuple[str, Decimal, list[Word]] | None:
    """The label and amount of a totals row: the last number and the text just left of it."""
    cells = row.cells()
    words = row.words
    for index in range(len(words) - 1, -1, -1):
        value = parse_number(words[index].text, mark)
        if value is not None:
            before = [w for w in words[:index] if not CURRENCY_MARK.fullmatch(w.text)]
            break
    else:
        return None
    if not before:
        return None
    nearest = [c for c in cells if c.x0 <= before[-1].x0]
    if not nearest:
        return None
    start = nearest[-1].x0
    label_words = [w for w in before if w.x0 >= start]
    # "Sales tax    7.5%" is one label however widely it is spaced
    if len(nearest) > 1 and re.fullmatch(r"[\d.%() @]+|\([A-Z]{3}\)", nearest[-1].text):
        label_words = [w for w in before if w.x0 >= nearest[-2].x0]
    return " ".join(w.text for w in label_words), value, [*label_words, words[index]]


def _read_table(pages: list[Page], mark: str) -> Table:
    table = Table()
    totals_edge = 0.0
    columns: list[Column] = []
    in_totals = closed = False  # past the lines; past the amount payable
    current: Draft | None = None
    waiting: list[Draft] = []  # text rows seen before the first figures of a line

    for page in pages:
        current = None
        index = 0
        while index < len(page.rows):
            row = page.rows[index]
            header, height = _header_at(page.rows, index)
            if header:
                left = min(c.x0 for c in header) - 40
                right = max(c.x1 for c in header) + 10
                table.areas.setdefault(row.page, (left, row.top, right, page.height))
                columns, current, in_totals, closed = header, None, False, False
                index += height
                continue
            index += 1
            if _is_furniture(row, page):
                table.used.update(row.words)
                continue

            found = _summary_value(row, mark)
            if found and NOT_A_CHARGE.search(" ".join(w.text for w in row.words)):
                table.used.update(row.words)
                continue
            draft = _read_row(row, columns, mark) if columns else None
            full_line = bool(
                draft
                and "amount" in draft.numbers
                and draft.numbers.keys() & {"qty", "price"}
                and (draft.description or draft.sku)
            )

            total = _total_label(found[0]) if found else None
            if found and total and not full_line:
                label, value, words = found
                totals_edge = words[-1].x1
                kind, rank = total
                in_totals, current = True, None
                table.used.update(words)
                if kind == "subtotal":
                    table.subtotal, table.adjustments = value, []
                elif kind == "tax":
                    table.tax = (table.tax or Decimal(0)) + value
                    if rate := re.search(r"(\d{1,2}(?:[.,]\d{1,4})?)\s?%", label):
                        table.tax_rate = Decimal(rate[1].replace(",", "."))
                    # a "total" with tax still to come was the total before tax
                    for figure in [f for f in table.payable if f[0] == 2]:
                        table.payable.remove(figure)
                        table.subtotal, closed = figure[1], False
                else:
                    table.payable.append((rank, value))
                    closed = bool(columns)
                continue
            if not columns or draft is None:
                continue
            if in_totals and not full_line:
                # any other amount in the totals column is a charge or a deduction
                if found and not closed:
                    label, value, words = found
                    if abs(words[-1].x1 - totals_edge) <= 15:
                        adjustment = Summary(label, value, row, words)
                        table.adjustments.append(adjustment)
                        table.all_adjustments.append(adjustment)
                        table.used.update(words)
                continue
            if full_line and in_totals:
                # lines after a subtotal show it was only a running one
                table.subtotal, table.adjustments, in_totals = None, [], False

            text = _label(" ".join(w.text for w in row.words if w.x0 >= columns[0].x0 - 40))
            if END_OF_TABLE.fullmatch(text):
                columns, current = [], None
            elif TABLE_HEADING.fullmatch(text) or re.match(r"(order ref|your order|po )", text):
                current = None
            elif "amount" in draft.numbers and (draft.description or draft.sku):
                for earlier in reversed(waiting):
                    _absorb(draft, earlier, before=True)
                waiting = []
                table.drafts.append(draft)
                current = draft
            elif "qty" in draft.numbers and "price" in draft.numbers:
                table.unreadable_rows = True
            elif draft.numbers.keys() - {"line"}:
                continue
            elif draft.description or draft.sku:
                if current and row.top - current.rows[-1].bottom <= 1.2 * row.size:
                    _absorb(current, draft, before=False)
                elif not current:
                    waiting = [
                        w for w in waiting if row.top - w.rows[-1].bottom <= 1.2 * row.size
                    ] + [draft]
    for draft in table.drafts:
        table.used.update(draft.words)
    return table


def _absorb(draft: Draft, extra: Draft, *, before: bool) -> None:
    """Adds a wrapped row's text to a line, if it is close enough to belong to it."""
    if before:
        if draft.rows[0].page != extra.rows[0].page:
            return
        if draft.rows[0].top - extra.rows[-1].bottom > 0.6 * draft.rows[0].size:
            return
        draft.rows[:0] = extra.rows
        draft.description[:0] = extra.description
        draft.sku[:0] = extra.sku
    else:
        draft.rows += extra.rows
        # "Ref. ABC-1" under a description names the item
        text = " ".join(extra.description)
        if MARKED_CODE.fullmatch(text) and not draft.sku:
            draft.sku.append(MARKED_CODE.sub(r"\1", text))
        else:
            draft.description += extra.description
            draft.sku += extra.sku
    draft.words += extra.words


def _picture_among_figures(pages: list[Page], table: Table) -> bool:
    """Whether an image sits where lines and totals are printed. A logo above them is fine."""
    for number, page in enumerate(pages, start=1):
        left, top, right, _ = table.areas.get(number, (0, page.height * 0.12, page.width, 0))
        for x0, y0, x1, y1 in page.images:
            if y1 > top and y0 < page.height * 0.9 and x1 > left and x0 < right:
                return True
    return False


def _box(line_no: int, page: Page, number: int, words: list[Word]) -> LineBox:
    left, top, right, bottom = page.visible
    width, height = right - left, bottom - top
    return LineBox(
        line_no=line_no,
        page=number,
        x0=max(0.0, (min(w.x0 for w in words) - left) / width),
        y0=max(0.0, (min(w.top for w in words) - top) / height),
        x1=min(1.0, (max(w.x1 for w in words) - left) / width),
        y1=min(1.0, (max(w.bottom for w in words) - top) / height),
    )


# --- Header fields ---------------------------------------------------------

NUMBER_LABELS = [
    "invoice number",
    "invoice no",
    "invoice #",
    "invoice num",
    "invoice ref",
    "invoice reference",
    "inv no",
    "document no",
    "document number",
    "bill number",
    "bill no",
    "our invoice",
    "invoice",
    "number",
    "no",
]
DATE_LABELS = [
    "invoice date",
    "date of issue",
    "issue date",
    "date issued",
    "tax date",
    "billing date",
    "document date",
    "issued on",
    "issued",
    "dated",
    "date",
]
PO_LABELS = [
    "purchase order number",
    "purchase order no",
    "purchase order ref",
    "purchase order",
    "customer po",
    "customer order",
    "customer ref",
    "po number",
    "po no",
    "po ref",
    "po #",
    "p o number",
    "p o no",
    "p o",
    "your order number",
    "your order no",
    "your order ref",
    "your order",
    "your po",
    "your reference",
    "your ref",
    "order reference",
    "order ref",
    "order number",
    "order no",
    "po",
]
REFERENCE = re.compile(r"(?=[^\d ]{0,20}\d)[A-Za-z0-9#/._-]{1,30}")
PREFIXED_REFERENCE = re.compile(r"(?i)(?:p\.?o\.?|order)[ #:-]{0,3}\d[A-Za-z0-9/-]{0,20}")


def _labelled(pages: list[Page], labels: list[str]) -> Iterator[str]:
    """Candidate values written beside or under each label, best label first."""
    for label in labels:
        words = r"[\s.]{0,3}".join(re.escape(part) for part in label.split())
        pattern = re.compile(rf"{words}(?![A-Za-z0-9-])\s?[.:#]{{0,3}}\s*(.*)", re.IGNORECASE)
        for page in pages:
            for index, row in enumerate(page.rows):
                cells = row.cells()
                for position, cell in enumerate(cells):
                    match = pattern.fullmatch(cell.text)
                    if not match:
                        continue
                    if match[1]:
                        yield match[1]
                        continue
                    if position + 1 < len(cells):
                        yield cells[position + 1].text
                    for below in page.rows[index + 1 : index + 4]:
                        if below.top - row.bottom > 2.5 * row.size:
                            break
                        aligned = [
                            c
                            for c in below.cells()
                            if abs(c.x0 - cell.x0) <= 15 or abs(c.x1 - cell.x1) <= 4
                        ]
                        if aligned:
                            yield aligned[0].text
                            break


def _invoice_number(pages: list[Page]) -> str | None:
    for value in _labelled(pages, NUMBER_LABELS):
        first = value.split()[0]
        if REFERENCE.fullmatch(first) and not parse_date(value):
            return first
    return None


def _po_reference(pages: list[Page]) -> str | None:
    for value in _labelled(pages, PO_LABELS):
        if parse_date(value):
            continue
        if match := PREFIXED_REFERENCE.match(value):
            return match[0]
        first = value.split()[0]
        if REFERENCE.fullmatch(first):
            return first
    return None


def _invoice_date(pages: list[Page], day_first: bool) -> date | None:
    for value in _labelled(pages, DATE_LABELS):
        if found := parse_date(value, day_first):
            return found
    return None


NOT_A_NAME = re.compile(
    r"(?i)\b(invoice|statement|receipt|credit note|remittance|bill to|sold to|customer|page)\b"
)


def _supplier_name(pages: list[Page]) -> str | None:
    """The most prominent name near the top of the first page."""
    if not pages:
        return None
    page = pages[0]
    candidates = [
        (cell, row)
        for row in page.rows
        if row.top < page.height * 0.3
        for cell in row.cells()
        if sum(c.isalpha() for c in cell.text) >= 4
        and not NOT_A_NAME.search(cell.text)
        and not parse_date(cell.text)
    ]
    if not candidates:
        return None
    best, row = max(candidates, key=lambda item: (round(item[0].size), -item[0].top))
    parts, bottom = [best.text], best.bottom
    for other, _ in candidates:
        wraps = (
            other.top > row.top
            and other.top - bottom < 0.6 * best.size
            and abs(other.size - best.size) < 0.5
            and abs(other.x0 - best.x0) < 3
        )
        if wraps:
            parts.append(other.text)
            bottom = other.bottom
    return " ".join(parts)


def _currency(text: str) -> str:
    if match := re.search(r"\b(USD|GBP|EUR|CAD|AUD)\b", text):
        return match[1]
    return "GBP" if "£" in text else "EUR" if "€" in text else "USD"


NOTES_HEADING = re.compile(
    r"(?i)(?:notes?|messages?|remarks|comments|memo|payment(?: details| terms| information)?"
    r"|terms(?: and conditions)?|remittance|bank details)\b\s?:?\s*(?P<rest>.*)"
)


def _is_money(word: Word, before: Word | None) -> bool:
    # the figure may be run together with its label, so the word need not parse
    if parse_date(word.text):
        return False
    if re.search(r"\d[.,]\d{2}(?:\)|-|CR)?$|[$£€]-?\d", word.text):
        return True
    return bool(before and CURRENCY_MARK.fullmatch(before.text) and parse_number(word.text))


def _unaccounted(pages: list[Page], used: set[Word]) -> bool:
    """Whether an amount set out like a charge or a total was not taken into the reading."""
    for page in pages:
        for row in page.rows:
            for cell in row.cells():
                words = [w for w in row.words if cell.x0 <= w.x0 and w.x1 <= cell.x1]
                # a figure inside a sentence is prose, not a charge
                if len(words) > 6 or INFORMATION.search(cell.text):
                    continue
                for before, word in zip([None, *words], words, strict=False):
                    if word not in used and _is_money(word, before):
                        return True
    return False


def _notes(pages: list[Page]) -> list[Word]:
    """The paragraphs under a notes or payment heading, one item per printed line."""
    found: list[Word] = []
    for page in pages:
        for index, row in enumerate(page.rows):
            for cell in row.cells():
                match = NOTES_HEADING.fullmatch(cell.text)
                if not match:
                    continue
                if match["rest"]:
                    found.append(replace(cell, text=match["rest"]))
                bottom = cell.bottom
                for below in page.rows[index + 1 :]:
                    column = [c for c in below.cells() if abs(c.x0 - cell.x0) <= 6]
                    if not column:
                        continue
                    if column[0].top - bottom > 1.5 * column[0].size:
                        break
                    found.append(column[0])
                    bottom = column[0].bottom
    return found


# --- Assembly ----------------------------------------------------------------


def _totals_agree(invoice: Invoice) -> bool:
    cent = Decimal("0.01")
    tax_due = (invoice.subtotal * invoice.tax_rate_percent / 100).quantize(cent, "ROUND_HALF_UP")
    return (
        all(abs(x.amount - x.quantity * x.unit_price) <= cent for x in invoice.lines)
        and abs(sum((x.amount for x in invoice.lines), Decimal(0)) - invoice.subtotal) <= cent
        and abs(tax_due - invoice.tax) <= cent
        and abs(invoice.subtotal + invoice.tax - invoice.total) <= cent
    )


def _lines(table: Table) -> tuple[list[InvoiceLine], list[Draft]]:
    """The table's lines, and the drafts they came from. A draft that fails is left out."""
    coded = any(_identify(draft)[0] for draft in table.drafts)
    lines: list[InvoiceLine] = []
    read: list[Draft] = []
    for draft in table.drafts:
        if line := _to_line(draft, len(lines) + 1, coded):
            lines.append(line)
            read.append(draft)
    return lines, read


def _adds_up_by_line(table: Table) -> bool:
    lines, read = _lines(table)
    cent = Decimal("0.01")
    return (
        bool(lines)
        and len(read) == len(table.drafts)
        and all(abs(x.amount - x.quantity * x.unit_price) <= cent for x in lines)
    )


def _read_figures(pages: list[Page]) -> tuple[Table, str, bool]:
    """The table, the decimal mark it was read with, and whether that mark is certain."""
    tables = {mark: _read_table(pages, mark) for mark in _decimal_marks(pages)}
    if len(tables) == 1:
        mark, table = next(iter(tables.items()))
        return table, mark, True
    one, other = tables["."], tables[","]
    if (_lines(one)[0], one.payable, one.tax) == (_lines(other)[0], other.payable, other.tax):
        return one, ".", True
    fitting = [mark for mark, table in tables.items() if _adds_up_by_line(table)]
    mark = fitting[0] if len(fitting) == 1 else "."
    return tables[mark], mark, len(fitting) == 1


def read_invoice(pdf: Path) -> ParsedInvoice:
    """Raises if the file cannot be opened as a PDF, for example when it needs a password."""
    pages, text, page_count, doubts = _load(pdf)
    table, _, certain = _read_figures(pages)
    lines, read = _lines(table)
    unreadable = table.unreadable_rows or len(read) < len(table.drafts)

    boxes: list[LineBox] = []
    for line, draft in zip(lines, read, strict=True):
        number = draft.rows[0].page
        on_page = {w for row in draft.rows if row.page == number for w in row.words}
        words = [w for w in draft.words if w in on_page]
        boxes.append(_box(line.line_no, pages[number - 1], number, words))
    for item in table.all_adjustments:
        discount = bool(DISCOUNT_WORDS.search(item.label))
        amount = -abs(item.value) if discount else item.value
        line_no = len(lines) + 1
        lines.append(
            InvoiceLine(
                line_no=line_no,
                kind=LineKind.DISCOUNT if amount < 0 else LineKind.FEE,
                description=item.label,
                quantity=Decimal(1),
                unit_price=amount,
                amount=amount,
            )
        )
        boxes.append(_box(line_no, pages[item.row.page - 1], item.row.page, item.words))

    currency = _currency(text)
    number_text = _invoice_number(pages)
    supplier = _supplier_name(pages)
    issued = _invoice_date(pages, day_first=currency in ("GBP", "EUR", "AUD"))
    po_reference = _po_reference(pages)
    total = max(table.payable)[1] if table.payable else None
    notes = _notes(pages)
    if not certain:
        doubts.append("a consistent number format")
    if len({value for _, value in table.payable}) > 1:
        doubts.append("a consistent total")
    if pages and _unaccounted(pages, table.used | set(notes)):
        doubts.append("every amount accounted for")
    if _picture_among_figures(pages, table):
        doubts.append("figures that are all text, not pictures")

    missing = [
        name
        for name, value in [
            ("invoice_number", number_text),
            ("supplier_name", supplier),
            ("invoice_date", issued),
            ("po_reference", po_reference),
            ("lines", lines if not unreadable else None),
            ("total", total),
        ]
        if value is None or value == []
    ] + doubts
    invoice = None
    complete = number_text and supplier and issued and lines and not unreadable
    if complete and total is not None and not doubts:
        assert number_text and supplier and issued
        tax = table.tax or Decimal(0)
        subtotal = table.subtotal
        if subtotal is None:
            subtotal = total - tax
        else:
            # fees and discounts listed after the subtotal still belong before tax
            for item in table.adjustments:
                is_discount = DISCOUNT_WORDS.search(item.label)
                subtotal += -abs(item.value) if is_discount else item.value
        rate = table.tax_rate
        if rate is None:
            rate = tax * 100 / subtotal if subtotal else Decimal(0)
        invoice = Invoice(
            invoice_number=number_text,
            supplier_name=supplier,
            invoice_date=issued,
            po_reference=po_reference,
            currency=currency,
            lines=lines,
            subtotal=subtotal,
            tax_rate_percent=rate,
            tax=tax,
            total=total,
            notes=" ".join(w.text for w in notes),
        )
    return ParsedInvoice(
        invoice=invoice,
        missing=missing,
        totals_agree=invoice is not None and _totals_agree(invoice),
        line_boxes=boxes,
        text=text,
        pages=page_count,
        doubts=doubts,
    )


def _match_score(line: InvoiceLine, rows: list[Row]) -> float:
    words = [w.text for row in rows for w in row.words]
    text = " ".join(words).lower()
    wanted = re.findall(r"[a-z0-9]+", line.description.lower())
    score = sum(w in text for w in wanted) / len(wanted) if wanted else 0.0
    if line.sku and line.sku.lower() in text:
        score += 3
    if any(line.amount in (parse_number(w, "."), parse_number(w, ",")) for w in words):
        score += 2
    return score


def boxes_for(pdf: Path, invoice: Invoice) -> list[LineBox]:
    """Locates the lines of an invoice that was read by other means."""
    pages = _load(pdf)[0]
    used: set[int] = set()
    boxes: list[LineBox] = []
    for line in invoice.lines:
        best: tuple[float, Page, list[Row]] | None = None
        for page in pages:
            for index, row in enumerate(page.rows):
                if id(row) in used:
                    continue
                # a wrapped description or a code may run onto the rows underneath
                candidates = [[row]]
                for below in page.rows[index + 1 : index + 5]:
                    rows = candidates[-1]
                    has_figures = any(
                        "." in w.text and parse_number(w.text) is not None for w in below.words
                    )
                    if has_figures or below.top - rows[-1].bottom > 1.2 * row.size:
                        break
                    if id(below) in used:
                        break
                    candidates.append([*rows, below])
                for rows in candidates:
                    score = _match_score(line, rows) - 0.01 * len(rows)
                    if best is None or score > best[0]:
                        best = score, page, rows
        if best and best[0] >= 1.9:
            _, page, rows = best
            used.update(id(row) for row in rows)
            words = [w for row in rows for w in row.words]
            boxes.append(_box(line.line_no, page, rows[0].page, words))
    return boxes
