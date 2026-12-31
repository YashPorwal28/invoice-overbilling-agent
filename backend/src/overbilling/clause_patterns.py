"""Reads the price terms of a contract clause with regular expressions.

Clause text comes from outside, so no pattern here nests one repetition inside another.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from overbilling.models import (
    AmbiguousTerm,
    Cap,
    Clause,
    ClauseReading,
    Discount,
    FeeExclusion,
    FixedPrice,
    Freight,
    Rule,
    Surcharge,
    Tier,
    VolumeTier,
)

NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d{1,15})(?:\.\d{1,6})?"
MONEY = re.compile(
    rf"(?:[$£€]|\b(?:USD|GBP|EUR)) ?({NUMBER})"
    rf"|(?<![\w.,])({NUMBER}) ?(?:USD|GBP|EUR|dollars|pounds|euros)\b"
)
PERCENT = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,4})?) ?(?:%|per ?cent\b|percent\b)", re.I)
CODE = re.compile(r"(?<![\w-])[A-Z]{1,8}(?:-[A-Z0-9]{1,12}){1,5}(?![\w-])")
MARKED_CODE = re.compile(
    r"(?:\b(?:[Ii]tem|[Cc]ode|SKU|[Pp]art(?: [Nn]o\.?| number)?|[Pp]roduct) |\[)"
    r"([A-Z]{1,8}(?:-[A-Z0-9]{1,12}){1,5})(?![\w-])"
)
SENTENCE_END = re.compile(r"(?<=\.) (?=[A-Z\[])")

# Sentences that only qualify a term. Left in, their words would suggest other terms.
CAVEAT = re.compile(
    r"not (?:be )?discounted|(?:does|do|shall) not apply|not carried forward|does not carry over"
    r"|exclusive of (?:sales )?(?:tax|vat)|no uplift",
    re.I,
)
# "section 2.3 of agreement X is replaced" says which clause changes, not what it says.
SUPERSESSION = re.compile(r"\b(?:section|clause|paragraph) \d", re.I)
NOT_A_PRICE_TERM = re.compile(
    r"\b(?:liabilit(?:y|ies)|liable|indemnif\w*|interest|overdue|late payments?|minimum order"
    r"|minimum (?:order )?value of (?:an|each) order|credit limit|damages|penalt(?:y|ies)"
    r"|warrant\w*|confidential\w*)\b"
    r"|\binsurance\b(?! (?:surcharge|fee|charge|levy))"
    r"|\bdiscount\b.{0,80}\b(?:paid|payment|settle\w*) within\b",
    re.I,
)
FEE_EXCLUSION = re.compile(
    r"\bno (?:other |additional |further )?(?:charge|fee|surcharge)s?\b.{0,100}?"
    r"\b(?:unless|except)\b"
    r"|\bnot (?:bill|charge|invoice|levy|add) any\b.{0,120}?\b(?:not|unless|except)\b"
    r"|\b(?:charges?|fees?) not (?:\w+ )?(?:named|listed|set out|specified|provided|agreed)\b"
    r"|\bonly (?:charges|fees)\b.{0,80}?\bmay\b"
    r"|\b(?:charges|fees) (?:set out|listed|named|specified)\b.{0,80}?\bare the only\b"
    r"|\bonly (?:the )?(?:charges|fees) (?:set out|listed|named|specified)\b",
    re.I,
)
VAGUE = re.compile(
    r"reasonabl|\bfair\b|sensible|customary|appropriate|competitive|market|from time to time"
    r"|as (?:may be )?agreed|mutually agreed|to be (?:agreed|confirmed|determined)|on application"
    r"|prevailing|usual|discretion|negotiat|in line with|current list",
    re.I,
)
LIMIT_BEFORE = re.compile(
    r"(?:no more than|not (?:be )?more than|not (?:to )?exceed(?:ing)?|maximum of|at most|up to"
    r"|limited to|limit of|capped at|ceiling of|allowance of)\W*$",
    re.I,
)
THRESHOLD_BEFORE = re.compile(
    r"(?:at least|reach(?:es)?|below|under|less than|over|above|exceed(?:s|ing)?|worth"
    r"|minimum(?: of)?|from)\W*$",
    re.I,
)
THRESHOLD_AFTER = re.compile(r"^ ?(?:or (?:more|over|above|higher)|and (?:above|over)|\+)", re.I)
FREIGHT = re.compile(
    r"\b(?:freight|carriage|shipping|postage|haulage|transport(?:ation)?"
    r"|delivery (?:charges?|costs?|fees?)|prices include delivery|delivery is (?:free|included)"
    r"|delivers at its own cost)\b",
    re.I,
)
NO_FREIGHT = re.compile(
    r"prices (?:include|are inclusive of) (?:delivery|carriage|freight|shipping)"
    r"|(?:carriage|delivery|freight|shipping|transport)(?: to site)? (?:is|are) "
    r"(?:included|free of charge|at no (?:extra )?(?:charge|cost))"
    r"|no (?:freight|carriage|delivery|shipping)(?: charges?)? (?:may|shall|will|is to) be "
    r"(?:charged|invoiced|billed|added)"
    r"|(?:shall|will|may) not (?:invoice|charge|bill)(?: for)? "
    r"(?:freight|carriage|delivery|shipping)"
    r"|(?:freight|carriage|delivery) allowance is nil|delivers at its own cost",
    re.I,
)
CHARGING = re.compile(r"charg|rate\b|cost|price|bill|invoic|payable", re.I)
DISCOUNT = re.compile(r"discount|rebate|reduced by|\bdeduct|(?:%|per ?cent) off\b", re.I)
GRANT = re.compile(
    r"(?:discount|rebate)s? (?:will|shall|may|can) (?:also )?be "
    r"(?:given|applied|granted|allowed|agreed)"
    r"|(?:grants?|allows?|gives?|offers?) (?:an? )?(?:\w+ )?(?:discount|rebate)",
    re.I,
)
CAP = re.compile(
    r"not exceed|no more than|not (?:be )?more than|\bcapped\b|\bcap\b|ceiling|maximum"
    r"|is the most|may carry more|limited to|charge limit",
    re.I,
)
PER_UNIT = re.compile(r"unit price|price per|per unit", re.I)
TIERED = re.compile(
    r"\bbelow\b|or more|and above|or over|\breach|\bband|\btier|quantity break|\bstep|\d\+"
    r"|\bfrom [\d,]+ |\d ?(?:to|-|\u2013) ?\d",
    re.I,
)
# a percentage that moves a price, unlike the one in "Ethanol 70%"
ADJUSTMENT = re.compile(
    r"(?:\bless\b|\bplus\b|\bminus\b|\bby\b|reduced|increas|decreas|discount)"
    r"\D{0,15}\d[\d.]{0,7} ?(?:%|per ?cent)"
    r"|\d ?(?:%|per ?cent) (?:off|discount|above|below|over|under|uplift|surcharge|of the)",
    re.I,
)
MARGINAL = re.compile(
    r"(?:each|every) additional|units? (?:above|over|beyond|in excess of)|in excess|the excess"
    r"|marginal|incremental",
    re.I,
)
PRICE_WORDS = re.compile(
    r"\bprice|\brate\b|charged|\bpays?\b|\beach\b|\bper\b|\bfor every\b|/", re.I
)
FEE_NAME = r"([A-Za-z][A-Za-z -]{1,50}?)"
FEE_PHRASINGS = [
    re.compile(p, re.I)
    for p in (
        rf"\bdescribed as (?:an? )?{FEE_NAME}(?= is\b| may\b)",
        rf"\b(?:(?:may|to) (?:add|charge|apply|levy|bill|invoice)|accepts|applies|pay)"
        rf" (?:an? ){FEE_NAME}"
        r"(?= of\b| not\b| at\b| up to\b| limited\b| capped\b| to\b|,|\.)",
        rf"\b(?:an? ){FEE_NAME}(?= (?:of )?(?:no more than|not more than|not exceeding|up to"
        r"|a maximum|at most))",
        rf"\b(?:an? ){FEE_NAME}(?= of (?:[$£€\d]|USD |GBP |EUR ))",
        rf"^(?:the |any )?{FEE_NAME}(?= (?:is|shall|may|will) (?:not (?:be )?(?:exceed|more)"
        r"|be (?:limited|capped)|limited|capped|permitted|charged))",
    )
]
FEE_HEAD = re.compile(
    r"surcharge|\bfee\b|levy|charge|deposit|handling|call-?out|premium|supplement", re.I
)


@dataclass
class Sentence:
    start: int
    end: int
    text: str


def _sentences(text: str) -> list[Sentence]:
    found, start = [], 0
    for gap in SENTENCE_END.finditer(text):
        found.append(Sentence(start, gap.start(), text[start : gap.start()]))
        start = gap.end()
    found.append(Sentence(start, len(text), text[start:]))
    return found


def _quote(text: str, sentences: list[Sentence], pattern: re.Pattern[str]) -> str:
    """The stretch of the clause from the first to the last sentence that matches."""
    hits = [s for s in sentences if pattern.search(s.text)] or sentences
    return text[hits[0].start : hits[-1].end]


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _amounts(text: str) -> list[tuple[Decimal, int, int]]:
    return [(_number(m[1] or m[2]), m.start(), m.end()) for m in MONEY.finditer(text)]


def _sku(clause: Clause, body: str) -> str | None:
    own = {clause.contract_id, clause.document_id}
    for text in (body, clause.heading):
        if marked := MARKED_CODE.search(text):
            return marked[1]
    for text in (body, clause.heading):
        codes = [c for c in CODE.findall(text) if c not in own]
        # "USB-C" is part of a name; stock codes carry a digit or several parts
        for code in codes:
            if any(ch.isdigit() for ch in code) or code.count("-") >= 2:
                return str(code)
    return None


Affects = Literal["price", "discount", "cap", "surcharge", "freight"]


def _ambiguous(
    clause: Clause, quote: str, affects: Affects, reason: str, sku: str | None = None
) -> list[Rule]:
    if len(quote) < 8:
        return []
    return [
        AmbiguousTerm(
            clause_id=clause.id, quote=quote, affects=affects, sku=sku, reason=reason[:200]
        )
    ]


TIER_BREAK = re.compile(
    r";|\n|(?<=\.) (?=[A-Z])|, (?=from |reducing |falling |dropping )| (?=- )"
    r"|,? and (?=at |from |[$£€]|USD )"
)
QUANTITY_CUES = [
    (re.compile(rf"(?<![\w.,])({NUMBER}) ?(?:to|-|\u2013) ?{NUMBER}(?![\w%]|[.,]\d)"), 0),
    (re.compile(rf"\bbetween ({NUMBER}) and {NUMBER}(?![\w%]|[.,]\d)"), 0),
    (
        re.compile(
            rf"(?<![\w.,])({NUMBER})(?: [a-z]{{1,12}})? ?"
            r"(?:or (?:more|over|above)|and (?:above|over)|\+)",
            re.I,
        ),
        0,
    ),
    (
        re.compile(
            rf"\b(?:from|reaches|reach|at least|starting at) ({NUMBER})(?![\w%]|[.,]\d)", re.I
        ),
        0,
    ),
    (re.compile(rf"\b(?:more than|over|above|exceeds) ({NUMBER})(?![\w%]|[.,]\d)", re.I), 1),
]
BASE_CUE = re.compile(r"\b(?:below|under|fewer than|less than|up to|as standard)\b", re.I)


def _tiers(body: str) -> list[Tier] | None:
    """Quantity floors and prices, or None if they cannot be paired up without guessing."""
    tiers: list[Tier] = []
    for part in TIER_BREAK.split(body):
        amounts = _amounts(part)
        if not amounts:
            continue
        if len(amounts) > 1 or amounts[0][0] <= 0:
            return None
        price, start, end = amounts[0]
        rest = f"{part[:start]} {part[end:]}"
        floor = None
        for cue, offset in QUANTITY_CUES:
            if found := cue.search(rest):
                floor = _number(found[1]) + offset
                break
        if floor is None:
            if tiers and not BASE_CUE.search(rest):
                return None
            floor = Decimal(0)
        tiers.append(Tier(min_quantity=floor, unit_price=price))
    tiers.sort(key=lambda t: t.min_quantity)
    floors = [t.min_quantity for t in tiers]
    return tiers if len(tiers) >= 2 and len(set(floors)) == len(floors) else None


def _item_rules(
    clause: Clause, body: str, sentences: list[Sentence], sku: str
) -> list[Rule] | None:
    amounts = _amounts(body)
    quote = _quote(body, sentences, MONEY)
    distinct = {value for value, _, _ in amounts}
    if CAP.search(body) and not PER_UNIT.search(body) and not TIERED.search(body):
        if len(distinct) == 1 and min(distinct) > 0:
            return [Cap(clause_id=clause.id, quote=quote, sku=sku, max_amount=min(distinct))]
        return _ambiguous(clause, body, "cap", "No single figure is given for the limit.", sku)
    if not amounts:
        if (VAGUE.search(body) and PRICE_WORDS.search(body)) or ADJUSTMENT.search(body):
            return _ambiguous(clause, body, "price", "No unit price is stated.", sku)
        return None
    if VAGUE.search(quote) and not TIERED.search(body):
        return _ambiguous(clause, quote, "price", "The price is left open.", sku)
    if len(distinct) > 1:
        tiers = None if MARGINAL.search(body) else _tiers(body)
        if tiers is None:
            return _ambiguous(clause, quote, "price", "The price bands cannot be read.", sku)
        return [VolumeTier(clause_id=clause.id, quote=quote, sku=sku, tiers=tiers)]
    price = min(distinct)
    if price <= 0 or ADJUSTMENT.search(body) or not PRICE_WORDS.search(body):
        return _ambiguous(clause, quote, "price", "The unit price cannot be read.", sku)
    return [FixedPrice(clause_id=clause.id, quote=quote, sku=sku, unit_price=price)]


def _discount(clause: Clause, body: str, sentences: list[Sentence]) -> list[Rule]:
    quote = _quote(body, sentences, DISCOUNT)
    percents = {_number(p) for p in PERCENT.findall(quote)}
    thresholds = {value for value, _, _ in _amounts(quote)}
    if len(percents) == 1 and len(thresholds) <= 1 and 0 < min(percents) < 100:
        return [
            Discount(
                clause_id=clause.id,
                quote=quote,
                percent=min(percents),
                min_goods_subtotal=min(thresholds, default=Decimal(0)),
            )
        ]
    if percents or thresholds or VAGUE.search(quote) or GRANT.search(quote):
        return _ambiguous(clause, quote, "discount", "No single discount rate can be read.")
    return []


def _freight(clause: Clause, body: str, sentences: list[Sentence]) -> list[Rule]:
    amounts = _amounts(body)
    if not amounts:
        if NO_FREIGHT.search(body):
            quote = _quote(body, sentences, NO_FREIGHT)
            if not VAGUE.search(quote):
                return [Freight(clause_id=clause.id, quote=quote, max_amount=Decimal(0))]
        if VAGUE.search(body) or PERCENT.search(body) or re.search(r"at cost", body, re.I):
            quote = _quote(body, sentences, FREIGHT)
            return _ambiguous(clause, quote, "freight", "No freight amount is stated.")
        return []

    limits: set[Decimal] = set()
    thresholds: set[Decimal] = set()
    for value, start, end in amounts:
        before, after = body[:start], body[end:]
        if LIMIT_BEFORE.search(before[-40:]):
            limits.add(value)
        elif THRESHOLD_AFTER.search(after) or THRESHOLD_BEFORE.search(before[-40:]):
            thresholds.add(value)
        else:
            limits.add(value)
    quote = _quote(body, sentences, MONEY)
    if len(limits) == 1 and len(thresholds) <= 1 and not PERCENT.search(quote):
        free_from = min(thresholds, default=None)
        if free_from is None or free_from > 0:
            return [
                Freight(
                    clause_id=clause.id,
                    quote=quote,
                    max_amount=min(limits),
                    free_from_goods_subtotal=free_from,
                )
            ]
    return _ambiguous(clause, quote, "freight", "The freight limit cannot be read.")


def _fee_name(body: str, sentences: list[Sentence]) -> str | None:
    for pattern in FEE_PHRASINGS:
        for sentence in sentences:
            for found in pattern.finditer(sentence.text):
                name = " ".join(found[1].split())
                # "may add a ..." names a fee by itself; looser phrasings need a fee word
                explicit = pattern in FEE_PHRASINGS[:2]
                if explicit or FEE_HEAD.search(name):
                    return name
    return None


def _surcharge(clause: Clause, body: str, sentences: list[Sentence], name: str) -> list[Rule]:
    mentions = re.compile(re.escape(name), re.I)
    first = _quote(body, sentences, mentions)
    percents = {_number(p) for p in PERCENT.findall(first)}
    amounts = {value for value, _, _ in _amounts(first)}
    if len(percents) + len(amounts) == 1 and min(percents | amounts) > 0:
        return [
            Surcharge(
                clause_id=clause.id,
                quote=first,
                name=name,
                max_percent_of_goods=min(percents, default=None),
                max_amount=min(amounts, default=None),
            )
        ]
    if percents or amounts or VAGUE.search(first):
        return _ambiguous(clause, first, "surcharge", f"The limit on the {name} is not clear.")
    return []


def _rules(clause: Clause) -> list[Rule]:
    text = " ".join(clause.text.split())
    # line breaks separate the rows of a price list, so keep them for the tier reader
    lined = "\n".join(" ".join(line.split()) for line in clause.text.splitlines())
    sentences = _sentences(text)

    if FEE_EXCLUSION.search(text):
        return [FeeExclusion(clause_id=clause.id, quote=_quote(text, sentences, FEE_EXCLUSION))]
    if NOT_A_PRICE_TERM.search(f"{clause.heading}. {text}"):
        return []

    kept = [
        s
        for s in sentences
        if not CAVEAT.search(s.text)
        and not (SUPERSESSION.search(s.text) and not MONEY.search(s.text))
    ]
    if not kept:
        return []
    start, end = kept[0].start, kept[-1].end
    body = text[start:end]
    kept = [Sentence(s.start - start, s.end - start, s.text) for s in kept]

    sku = _sku(clause, body)
    if sku:
        # the same words with their line breaks, for the tier reader
        if "\n" in lined and (tiers := _listed_tiers(lined)):
            return [
                VolumeTier(
                    clause_id=clause.id,
                    quote=_quote(body, kept, MONEY),
                    sku=sku,
                    tiers=tiers,
                )
            ]
        rules = _item_rules(clause, body, kept, sku)
        if rules is not None:
            return rules
    if DISCOUNT.search(body):
        return _discount(clause, body, kept)
    name = _fee_name(body, kept)
    if name and not FREIGHT.search(name):
        return _surcharge(clause, body, kept, name)
    if FREIGHT.search(body) and (
        MONEY.search(body) or CHARGING.search(body) or NO_FREIGHT.search(body)
    ):
        return _freight(clause, body, kept)
    priced = re.search(r"\bprices?\b|\brates?\b", clause.heading, re.I)
    if priced and not sku and VAGUE.search(body) and CHARGING.search(body):
        return _ambiguous(clause, body, "price", "No unit price is stated.")
    return []


def _listed_tiers(lined: str) -> list[Tier] | None:
    """Price bands set out one per line."""
    rows = [line for line in lined.split("\n") if re.match(r"[-\u2022*\u2013] ", line)]
    if len(rows) < 2 or MARGINAL.search(lined):
        return None
    return _tiers("\n".join(row[2:] for row in rows))


def read_clause(clause: Clause) -> ClauseReading:
    return ClauseReading(rules=_rules(clause))
