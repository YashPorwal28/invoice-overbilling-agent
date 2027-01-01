"""Turn a supplier's terms into contract documents, their rules and their PDFs."""

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from random import Random
from typing import Any, Literal
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from overbilling.datagen import wording_dev, wording_heldout
from overbilling.datagen.suppliers import Change, Supplier
from overbilling.datagen.terms import CENT, money
from overbilling.datagen.wording import Item, Wording, Wordings, long_date
from overbilling.models import (
    AmbiguousTerm,
    Cap,
    Clause,
    Discount,
    FeeExclusion,
    FixedPrice,
    Freight,
    Rule,
    Surcharge,
    Tier,
    VolumeTier,
)

BUYER = "Aldergate Holdings Ltd"
VAGUE_SURCHARGE = {"dev": "peak season supplement", "heldout": "winter demand premium"}


@dataclass
class Product:
    sku: str
    name: str
    unit: str
    price: Decimal  # before any amendment

    def item(self) -> Item:
        return Item(self.sku, self.name, "unit" if self.unit == "each" else self.unit)


@dataclass
class Document:
    id: str
    contract_id: str
    supplier_id: str
    kind: Literal["base", "amendment"]
    amendment_no: int
    title: str
    effective_from: date
    effective_to: date | None
    clauses: list[Clause] = field(default_factory=list)


@dataclass
class Contract:
    id: str
    supplier: Supplier
    products: list[Product]
    documents: list[Document] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)

    @property
    def clauses(self) -> dict[str, Clause]:
        return {c.id: c for d in self.documents for c in d.clauses}


DISTRACTORS = [
    (
        "Payment terms",
        "Undisputed invoices are payable within {days} days of receipt. A disputed amount may be "
        "withheld while the parties resolve it.",
    ),
    (
        "Invoice requirements",
        "Each invoice states the purchase order reference, the item codes, the quantities and "
        "the unit rates charged.",
    ),
    (
        "Minimum order",
        "The Supplier may decline an order with a goods value below ${minimum}. An order the "
        "Supplier accepts carries no small-order charge.",
    ),
    (
        "Delivery times",
        "The Supplier aims to deliver within {lead} working days of accepting an order and will "
        "tell the Buyer promptly of any expected delay.",
    ),
    (
        "Inspection and returns",
        "The Buyer may reject goods that are damaged or do not match the order within {days} days "
        "of delivery. The Supplier collects rejected goods at its own cost.",
    ),
    (
        "Warranty",
        "The Supplier warrants that goods are free from defects in materials and workmanship for "
        "{months} months from delivery.",
    ),
    (
        "Limitation of liability",
        "Neither party is liable for indirect or consequential loss. Each party's total liability "
        "in a contract year is limited to the sums paid in that year.",
    ),
    (
        "Confidentiality",
        "Each party keeps the other's commercial information confidential during the agreement "
        "and for {years} years afterwards.",
    ),
    (
        "Termination",
        "Either party may terminate on {days} days' written notice. Orders already accepted are "
        "completed on the terms of this agreement.",
    ),
    (
        "Data protection",
        "Each party handles personal data only as needed to perform this agreement and in "
        "accordance with applicable law.",
    ),
    (
        "Governing law",
        "This agreement is governed by the law of the State of Delaware and its courts have "
        "jurisdiction over any dispute arising from it.",
    ),
]


def wordings_for(split: str) -> Wordings:
    return wording_dev.WORDINGS if split == "dev" else wording_heldout.WORDINGS


class _Writer:
    """Numbers the clauses of one document and records the rules they carry."""

    def __init__(self, contract: Contract, document: Document) -> None:
        self.contract = contract
        self.document = document
        self.group = 1
        self.number = 0

    def next_group(self) -> None:
        self.group += 1
        self.number = 0

    def add(self, wording: Wording, *rules: Callable[[str, str], Rule]) -> None:
        heading, marked = wording
        self.number += 1
        section = f"{self.group}.{self.number}"
        clause_id = f"{self.document.id}#{section}"
        quote = re.search(r"\[\[(.*?)\]\]", marked, re.S)
        text = marked.replace("[[", "").replace("]]", "").replace("<br/>", "\n")
        document = self.document
        document.clauses.append(
            Clause(
                id=clause_id,
                document_id=document.id,
                contract_id=document.contract_id,
                supplier_id=document.supplier_id,
                document_kind=document.kind,
                amendment_no=document.amendment_no,
                section=section,
                heading=heading,
                text=text.replace("&nbsp;", " "),
                effective_from=document.effective_from,
                effective_to=document.effective_to,
            )
        )
        for rule in rules:
            assert quote is not None
            exact = quote[1].replace("<br/>", "\n").replace("&nbsp;", " ")
            self.contract.rules.append(rule(clause_id, exact))


def _rule(kind: type, **values: Any) -> Callable[[str, str], Rule]:
    def make(clause_id: str, quote: str) -> Rule:
        rule: Rule = kind(clause_id=clause_id, quote=quote, **values)
        return rule

    return make


def _round_quantity(value: Decimal) -> Decimal:
    digits = max(len(str(int(value))) - 2, 0)
    step = Decimal(10) ** digits
    # int() keeps the result out of exponent notation, which would reach the PDFs.
    return Decimal(max(int((value / step).to_integral_value() * step), 2))


class _Prices:
    """Derives amended and tier prices, keeping every price of a SKU distinct."""

    def __init__(self) -> None:
        self.used: set[tuple[str, Decimal]] = set()

    def make(self, product: Product, factor: str) -> Decimal:
        step = Decimal("0.0001") if product.price < 1 else CENT
        price = (product.price * Decimal(factor)).quantize(step, rounding=ROUND_HALF_UP)
        while (product.sku, price) in self.used:
            price += step
        self.used.add((product.sku, price))
        return price


def _tiers(prices: _Prices, product: Product, factors: tuple[str, ...]) -> list[Tier]:
    floors = [
        Decimal(1),
        _round_quantity(Decimal(500) / product.price),
        _round_quantity(Decimal(1400) / product.price),
    ]
    return [
        Tier(min_quantity=q, unit_price=prices.make(product, f))
        for q, f in zip(floors, factors, strict=True)
    ]


def _add_tiers(writer: _Writer, words: Wordings, index: int, p: Product, tiers: list[Tier]) -> None:
    pairs = [(t.min_quantity, t.unit_price) for t in tiers]
    writer.add(
        words.tiers[index % len(words.tiers)](p.item(), pairs),
        _rule(VolumeTier, sku=p.sku, tiers=tiers),
    )


def _add_fixed(writer: _Writer, words: Wordings, index: int, p: Product, price: Decimal) -> None:
    writer.add(
        words.fixed[index % len(words.fixed)](p.item(), price),
        _rule(FixedPrice, sku=p.sku, unit_price=price),
    )


def _add_surcharge(
    writer: _Writer, words: Wordings, index: int, name: str, mode: str, limit: Decimal
) -> None:
    percent = limit if mode == "percent" else None
    amount = money(limit) if mode == "amount" else None
    writer.add(
        words.surcharge[index % len(words.surcharge)](name, percent, amount),
        _rule(Surcharge, name=name, max_percent_of_goods=percent, max_amount=amount),
    )


def build_contract(supplier: Supplier, index: int, seed: int) -> Contract:
    """index is the supplier's position within its split; it rotates the phrasings."""
    rng = Random(f"{seed}:contract:{supplier.id}")
    words = wordings_for(supplier.split)
    products = []
    for spec in supplier.items:
        sku, name, unit, base_price = spec.split("|")
        products.append(Product(sku, name, unit, Decimal(base_price)))
    contract = Contract(f"CON-{1000 + int(supplier.id[-2:])}", supplier, products)
    prices = _Prices()

    start = date(2025, 1, 6) + timedelta(days=int(supplier.id[-2:]))
    base = Document(
        contract.id,
        contract.id,
        supplier.id,
        "base",
        0,
        f"Supply Agreement {contract.id}",
        start,
        None,
    )
    contract.documents.append(base)
    writer = _Writer(contract, base)
    writer.add(
        (
            "Scope",
            f"{supplier.name} (the Supplier) supplies {supplier.trade} goods and services to "
            f"{BUYER} (the Buyer) against purchase orders issued under this agreement.",
        )
    )
    writer.add(words.rates_in_force[index % len(words.rates_in_force)])
    writer.add(
        (
            "Orders",
            "An order is binding once the Supplier confirms it. Goods are recorded as received "
            "on a signed delivery note.",
        )
    )

    writer.next_group()
    special = products[6]
    for i, product in enumerate(products[:6]):
        if i in (1, 3):
            tiers = _tiers(prices, product, ("1", "0.93", "0.86"))
            _add_tiers(writer, words, index + i // 2, product, tiers)
        else:
            _add_fixed(writer, words, index + i, product, prices.make(product, "1"))
    if supplier.unclear == "price":
        writer.add(
            words.vague_price[0](special.item()),
            _rule(AmbiguousTerm, affects="price", sku=special.sku, reason="no stated price"),
        )
    elif supplier.unclear in ("cap", "conflict"):
        _add_fixed(writer, words, index + 2, special, prices.make(special, "1"))

    writer.next_group()
    if supplier.discount:
        percent, minimum = map(Decimal, supplier.discount)
        writer.add(
            words.discount[index % len(words.discount)](percent, minimum),
            _rule(Discount, percent=percent, min_goods_subtotal=minimum),
        )
    capped = products[4]
    cap = money(capped.price * _round_quantity(Decimal(700) / capped.price))
    writer.add(
        words.cap[index % len(words.cap)](capped.item(), cap),
        _rule(Cap, sku=capped.sku, max_amount=cap),
    )
    if supplier.unclear == "cap":
        writer.add(
            words.vague_cap[0](special.item()),
            _rule(AmbiguousTerm, affects="cap", sku=special.sku, reason="no stated ceiling"),
        )

    writer.next_group()
    mode, limit_text, free_text = supplier.freight
    if mode == "vague":
        writer.add(
            words.vague_freight[0],
            _rule(AmbiguousTerm, affects="freight", reason="no stated freight limit"),
        )
    else:
        freight_limit = money(Decimal(limit_text))
        free = Decimal(free_text) if free_text else None
        writer.add(
            words.freight[index % len(words.freight)](freight_limit, free),
            _rule(Freight, max_amount=freight_limit, free_from_goods_subtotal=free),
        )
    name, surcharge_mode, cap_text = supplier.surcharge
    _add_surcharge(writer, words, index, name, surcharge_mode, Decimal(cap_text))
    if supplier.unclear == "surcharge":
        writer.add(
            words.vague_surcharge[0](VAGUE_SURCHARGE[supplier.split]),
            _rule(
                AmbiguousTerm,
                affects="surcharge",
                sku=VAGUE_SURCHARGE[supplier.split],
                reason="no limit",
            ),
        )
    writer.add(words.fee_exclusion[index % len(words.fee_exclusion)], _rule(FeeExclusion))
    if supplier.unclear == "conflict":
        price = prices.make(special, "1.14")
        _add_fixed(writer, words, index, special, price)

    writer.next_group()
    wanted = min(len(DISTRACTORS), rng.randint(18, 21) - len(base.clauses))
    for heading, text in sorted(rng.sample(DISTRACTORS, wanted), key=DISTRACTORS.index):
        writer.add(
            (
                heading,
                text.format(
                    days=rng.choice([14, 30, 45, 60]),
                    minimum=rng.choice([75, 100, 150]),
                    lead=rng.choice([3, 5, 7]),
                    months=rng.choice([6, 12, 24]),
                    years=rng.choice([2, 3, 5]),
                ),
            )
        )

    for number, changes in enumerate(supplier.amendments, 1):
        _amend(contract, words, prices, index, number, changes)
    return contract


def _amend(
    contract: Contract,
    words: Wordings,
    prices: _Prices,
    index: int,
    number: int,
    changes: tuple[Change, ...],
) -> None:
    supplier = contract.supplier
    month = [5, 10, 15][number - 1] + int(supplier.id[-2:]) % 3
    start = date(2025 + (month - 1) // 12, (month - 1) % 12 + 1, 1)
    temporary = changes[0] in ("promo", "uplift")
    end = None
    if temporary:
        year, last = start.year + (start.month + 1) // 12, (start.month + 1) % 12 + 1
        end = date(year, last, calendar.monthrange(year, last)[1])
    document = Document(
        f"{contract.id}-A{number}",
        contract.id,
        supplier.id,
        "amendment",
        number,
        f"Amendment No. {number} to Supply Agreement {contract.id}",
        start,
        end,
    )
    base = contract.documents[0]
    contract.documents.append(document)
    writer = _Writer(contract, document)
    leads = words.temporary_lead if temporary else words.amendment_lead

    for change in changes:
        position = {"reduce": 0, "increase": 0, "tiers": 1, "promo": 2, "uplift": 5}.get(change)
        sku = contract.products[position].sku if position is not None else None
        replaced = next(
            r
            for r in contract.rules
            if r.clause_id.startswith(f"{base.id}#")
            and (r.kind == "surcharge" if sku is None else getattr(r, "sku", None) == sku)
        )
        lead = leads[(index + number) % len(leads)].format(
            section="\xa0" + replaced.clause_id.split("#")[1],
            agreement=contract.id,
            start=long_date(start),
            end=long_date(end) if end else "",
        )
        lead = lead.replace(" \xa0", "\xa0")
        before = len(document.clauses)
        if change == "surcharge":
            name, mode, old = supplier.surcharge
            lower = Decimal(old) - 1 if mode == "percent" else Decimal(old) * Decimal("0.75")
            _add_surcharge(writer, words, index + 1, name, mode, lower)
        else:
            assert position is not None
            product = contract.products[position]
            if change == "tiers":
                tiers = _tiers(prices, product, ("0.95", "0.88", "0.81"))
                _add_tiers(writer, words, index + 1, product, tiers)
            else:
                factor = {"reduce": "0.9", "increase": "1.08", "promo": "0.84", "uplift": "1.12"}
                price = prices.make(product, factor[change])
                _add_fixed(writer, words, index + 1, product, price)
        clause = document.clauses[before]
        document.clauses[before] = clause.model_copy(update={"text": lead + clause.text})

    writer.next_group()
    writer.add(words.unchanged[index % len(words.unchanged)])


TITLE = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=15, leading=19, spaceAfter=4)
PARTIES = ParagraphStyle("parties", fontName="Helvetica", fontSize=9.5, leading=13)
HEADING = ParagraphStyle(
    "heading", fontName="Helvetica-Bold", fontSize=10.5, leading=14, spaceBefore=9, spaceAfter=2
)
BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=13.5)


def render_contract(document: Document, supplier: Supplier, path: Path) -> None:
    def footer(canvas: Canvas, doc: SimpleDocTemplate) -> None:
        canvas.setFont("Helvetica", 8)
        canvas.setFillColorRGB(0.4, 0.4, 0.4)
        canvas.drawString(62, 36, f"{document.id} | Page {doc.page}")
        canvas.drawRightString(A4[0] - 62, 36, "Commercial in confidence")

    if document.effective_to:
        period = (
            f"Applies from {long_date(document.effective_from)} to "
            f"{long_date(document.effective_to)} inclusive."
        )
    else:
        period = f"Effective from {long_date(document.effective_from)}."
    story = [
        Paragraph(escape(document.title), TITLE),
        Paragraph(escape(f"Between {supplier.name} and {BUYER}. {period}"), PARTIES),
        Spacer(1, 8),
    ]
    for clause in document.clauses:
        story.append(
            KeepTogether(
                [
                    Paragraph(f"{clause.section}&nbsp; {escape(clause.heading)}", HEADING),
                    Paragraph(escape(clause.text).replace("\n", "<br/>"), BODY),
                ]
            )
        )
    SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=56,
        rightMargin=56,
        topMargin=56,
        bottomMargin=60,
        title=document.title,
        author=supplier.name,
        invariant=1,
    ).build(story, onFirstPage=footer, onLaterPages=footer)
