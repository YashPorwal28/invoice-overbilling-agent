"""Reads the price terms of a contract clause with regular expressions.

Clause text comes from outside, so no pattern here nests one repetition inside another.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from overbilling.engine import FREIGHT_WORDS, slot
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
SENTENCE_END = re.compile(r"(?<=\.)(?<!approx\.) (?=[A-Z\[])")

# Sentences that only qualify a term. Left in, their words would suggest other terms.
CAVEAT = re.compile(
    r"not (?:be )?(?:discounted|carried (?:forward|over))"
    r"|(?:do|does|shall|will) not (?:apply|carry)"
    r"|\bexclu(?:sive|ding|des?) (?:of )?(?:any )?(?:sales )?(?:tax|vat)\b"
    r"|\bno (?:uplift|premium|supplement) (?:applies|is (?:payable|made|charged))",
    re.I,
)
# "section 2.3 of agreement X is replaced" says which clause changes, not what it says.
SUPERSESSION = re.compile(r"\b(?:section|clause|paragraph) \d", re.I)
NOT_A_PRICE_TERM = re.compile(
    r"\b(?:liabilit(?:y|ies)|liable|indemnif\w*|interest|overdue|late payments?|minimum order"
    r"|minimum (?:order )?value of (?:an|each) order|credit limit|damages|penalt(?:y|ies)"
    r"|warrant\w*|confidential\w*)\b"
    r"|\binsurance\b(?! (?:surcharge|fee|charge|levy))"
    r"|\bdiscount\b.{0,80}\b(?:paid|payment|settle\w*) within\b"
    r"|\bsmall[- ]order\b|\b(?:declin|reject|refus)\w* (?:an? )?orders?\b",
    re.I,
)
STATES_PRICE = re.compile(r"\bunit price\b|\bprice (?:of|per)\b", re.I)
# a condition on when a term holds, which no rule can express
CONDITION = re.compile(
    r"\b(?:do|does|shall|will) not apply (?:to|where|when|if|for|during|on)\b"
    r"(?! (?:the )?(?:carriage|freight|delivery|shipping|surcharges?|fees?|tax|vat|charges?)\b)"
    r"|\b(?:except|unless|only)(?: that)? (?:for|where|when|if|on|in the case of)\b"
    r"|\bprovided that\b|\bsubject to (?:availability|review|change|adjustment|indexation)\b",
    re.I,
)
CHARGE_NOUN = r"(?:charges?|fees?|surcharges?|costs?|levy|levies|extras?|amounts?)"
NOT_ALLOWED = (
    r"(?:named|listed|set out|specified|provided(?: for)?|agreed|stated|mentioned|included)"
)
FEE_EXCLUSION = re.compile(
    rf"\bno (?:\w+,? (?:or |and )?){{0,5}}?{CHARGE_NOUN}\b.{{0,100}}?"
    r"\b(?:unless|except|other than|save)\b"
    r"|(?<!at )\bno (?:other|additional|further|extra) "
    rf"(?:\w+,? (?:or |and )?){{0,3}}?{CHARGE_NOUN}\b"
    rf"|\b(?:may|shall|will|must|can) ?not (?:add|charge|bill|invoice|levy|impose) any "
    rf"(?:other |additional |further |extra )?{CHARGE_NOUN}\b"
    rf"|\bnot (?:be )?(?:liable|obliged|required) (?:to pay |for )any (?:other )?{CHARGE_NOUN}\b"
    rf"|\bnot (?:pay|accept) any {CHARGE_NOUN}\b.{{0,80}}?\bnot\b"
    rf"|\b(?:additional|extra|other|further) {CHARGE_NOUN} (?:will|shall|may|can) not be "
    r"(?:paid|accepted|allowed|charged|invoiced|billed)\b"
    rf"|\bnothing (?:beyond|other than|except|besides)\b.{{0,40}}?{CHARGE_NOUN}\b"
    rf"|\b{CHARGE_NOUN} other than (?:those|the ones)\b.{{0,100}}?"
    r"\b(?:rejected|not (?:be )?(?:paid|payable|accepted))\b"
    rf"|\blist of (?:\w+ ){{0,3}}?{CHARGE_NOUN}\b.{{0,60}}?\bexhaustive\b"
    r"|\b(?:not|never) (?:be )?(?:bill|charge|invoice|levy|add|impose|pay)\w* (?:for )?any\b"
    r".{0,120}?\b(?:not|unless|except|other than)\b"
    rf"|\b{CHARGE_NOUN} (?:that (?:is|are) )?not (?:expressly |specifically )?{NOT_ALLOWED}\b"
    rf"|\bonly (?:the )?{CHARGE_NOUN} {NOT_ALLOWED}\b"
    rf"|\bonly {CHARGE_NOUN}\b.{{0,80}}?\bmay (?:be )?(?:invoiced?|charged?|billed?)\b"
    rf"|\b{CHARGE_NOUN} {NOT_ALLOWED}\b.{{0,80}}?\b(?:are the only|exhaustive)\b"
    rf"|\b(?:all|any) other {CHARGE_NOUN} (?:are |is )?"
    r"(?:excluded|not (?:payable|permitted|allowed|accepted|chargeable))",
    re.I,
)
VAGUE = re.compile(
    r"reasonabl|\bfair\b|sensible|customary|appropriate|competitive|market|from time to time"
    r"|as (?:may be )?agreed|mutually agreed|to be (?:agreed|confirmed|determined)|on application"
    r"|prevailing|usual|discretion|negotiat|in line with|current list",
    re.I,
)
# A term the supplier may or may not honour, or a figure that is only near the mark. "May
# charge at most" is neither: it permits a charge and bounds it.
HEDGED = re.compile(
    r"\bdiscretion(?:ary)?\b|\bat (?:our|its|their) option\b|\bcustomary\b|\bindicative\b"
    r"|\b(?:usually|typically|normally|generally|ordinarily|thereabouts)\b"
    r"|\bwe may (?:choose|decide|elect)\b"
    r"|\b(?:about|around|approximately|approx\.?|roughly|circa|in the region of)"
    r" (?:(?:[$£€]|USD |GBP |EUR ) ?\d"
    r"|\d[\d.,]* ?(?:%|per ?cent|USD|GBP|EUR|dollars|pounds|euros))",
    re.I,
)
# for a discount, permission to give one is no promise of it
MAY_DISCOUNT = re.compile(
    r"\bmay (?:be )?(?:given|granted|offered)\b|\bmay (?:give|grant|offer|apply)\b"
    r"|\bmay be (?:applied|allowed)\b",
    re.I,
)
LIMIT_BEFORE = re.compile(
    r"(?:(?:no|not)(?: be)? (?:more|greater|higher) than|not (?:to |be )?exceed(?:ing)?"
    r"|not in excess of|maximum(?: (?:of|charge of|amount of))?|ceiling of|cap of|at most|up to"
    r"|limit(?:ed)? (?:of|to|at)|capped at|allowance of)\W*$",
    re.I,
)
THRESHOLD_BEFORE = re.compile(
    r"(?:at least|reach(?:es)?|below|under|less than|over|above|exceed(?:s|ing)?|worth"
    r"|minimum(?: of)?|from|more than)\W*$",
    re.I,
)
THRESHOLD_AFTER = re.compile(
    r"^ ?(?:or (?:more|over|above|higher|greater)|and (?:above|over|upwards)|\+)", re.I
)
CARRIAGE = rf"(?:{'|'.join(sorted(FREIGHT_WORDS, key=len, reverse=True))})"
THEIRS = r"(?:its|their|the (?:supplier|seller|vendor)['\u2019]?s?)"
UNCHARGED = (
    r"(?:included|free(?: of charge)?|at no (?:extra |additional )?(?:charge|cost)|nil|zero"
    rf"|not (?:charged|chargeable|payable)|at {THEIRS} (?:own )?(?:cost|expense))"
)
FREIGHT = re.compile(
    r"\b(?:freight|carriage|shipping|postage|haulage|transport(?:ation)?|courier|express delivery"
    r"|delivery (?:charges?|costs?|fees?)|(?:prices?|rates?) (?:include|are inclusive of) delivery"
    rf"|delivery is (?:free|included)|deliver\w* (?:free of charge|at {THEIRS}))",
    re.I,
)
NO_FREIGHT = re.compile(
    r"(?:prices?|rates?) (?:includes?|(?:is |are )?(?:inclusive of|including))"
    rf" (?:all )?{CARRIAGE}"
    rf"|{CARRIAGE}(?: charges?| costs?| fees?)?(?: to [\w ]{{1,20}}?)? (?:is|are|shall be|will be)"
    rf" {UNCHARGED}"
    rf"|{CARRIAGE}(?: charges?| costs?| fees?)? (?:shall|will|may|must|is to|can) not be"
    r" (?:charged|invoiced|billed|added|levied)"
    rf"|no {CARRIAGE}(?: charges?| costs?| fees?)? (?:may|shall|will|is to|can) be"
    r" (?:charged|invoiced|billed|added|made|levied)"
    rf"|no {CARRIAGE} (?:charge|cost|fee)s? (?:appl(?:y|ies)|(?:is|are) (?:payable|made))"
    rf"|(?:not|never) (?:be )?(?:invoice|charge|bill|add)\w* (?:for )?(?:any )?{CARRIAGE}"
    rf"|{CARRIAGE} (?:allowance|charge|limit) (?:is )?(?:nil|zero)"
    rf"|(?:deliver|ship)\w* (?:free of charge|at {THEIRS} (?:own )?(?:cost|expense))"
    rf"|\bfree {CARRIAGE}\b",
    re.I,
)
CHARGING = re.compile(r"charg|rate\b|cost|price|bill|invoic|payable", re.I)
DISCOUNT = re.compile(
    r"discount|rebate|reduc(?:ed|tion) (?:by|of)|\bdeduct|(?:%|per ?cent) (?:off|reduction)\b"
    r"|\bcredit \d{1,2}(?:\.\d+)? ?(?:%|per ?cent)",
    re.I,
)
# money words that make an unread figure worth a person's attention
MONEY_TERM = re.compile(
    r"discount|rebate|reduction|surcharge|\bfees?\b|levy|charg|freight|carriage|deposit", re.I
)
# wording that bounds a total; a single figure beside it is never a price
BOUND = re.compile(
    r"\bat most\b|\bmaximum\b|\bceiling\b|\bcap(?:ped|s)?\b|\blimit(?:ed|s)?\b|\bexceed"
    r"|\bup to\b|\b(?:no|not)\b.{0,40}?\b(?:more|greater|higher) than\b|\babove\b"
    r"|\bin excess of\b|\bthe most\b",
    re.I,
)
GRANT = re.compile(
    r"(?:discount|rebate)s? (?:will|shall|may|can) (?:also )?be "
    r"(?:given|applied|granted|allowed|agreed)"
    r"|(?:grants?|allows?|gives?|offers?) (?:an? )?(?:\w+ )?(?:discount|rebate)",
    re.I,
)
CAP = re.compile(
    r"not (?:to |be )?exceed|\bexceed\w* (?:no|not)\b"
    r"|\b(?:no|not)\b.{0,60}?\b(?:more|greater|higher) than\b"
    r"|\bcap(?:ped|s)?\b|\bceiling\b|\bmaximum\b|\bthe most\b|\blimit(?:ed)?\b|\bup to\b"
    r"|not in excess of",
    re.I,
)
PER_UNIT = re.compile(r"unit price|price per|per unit", re.I)
# a sum spoken of per invoice is a price only where the clause also speaks of a unit
PER_INVOICE = re.compile(r"\b(?:per|each|any|one|single|an|every) (?:one |single )?invoice\b", re.I)
OF_A_UNIT = re.compile(
    r"\bunit (?:price|rate|cost)\b|\bper (?!invoice|order)[a-z]|\beach\b(?! (?:invoice|order))"
    r"|/[a-z]|\bfor every\b|\ban? (?:unit|piece)\b",
    re.I,
)
# names a fee that no phrasing above introduces
ANY_FEE = re.compile(
    r"\b((?:[a-z][a-z-]{0,20} ){0,2}(?:surcharge|levy|supplement)(?: for [a-z]{1,20})?)\b", re.I
)
NOT_PART_OF_A_NAME = {
    "a",
    "an",
    "the",
    "any",
    "maximum",
    "of",
    "permitted",
    "additional",
    "as",
    "such",
    "each",
}
CODE_LIST = re.compile(rf"(?:{CODE.pattern})(?:(?:, | and | & |, and )(?:{CODE.pattern}))+")
TIERED = re.compile(
    r"\bbelow\b|or more|and above|or over|\breach|\bband|\btier|quantity break|\bstep|\d\+"
    r"|\bfrom [\d,]+ |\d ?(?:to|-|\u2013) ?\d|\b(?:more than|at least) [\d,]+(?![\d,]| ?%)"
    r"|[\d,]+ (?:units|items|pieces)\b",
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
    bounded = BOUND.search(body) is not None
    if bounded and len(distinct) <= 1 and PER_UNIT.search(body):
        return _ambiguous(clause, body, "price", "Only a limit on the price is stated.", sku)
    if (CAP.search(body) or bounded) and not PER_UNIT.search(body):
        if len(distinct) > 1 and TIERED.search(body):
            pass
        elif len(distinct) == 1 and min(distinct) > 0 and not TIERED.search(body):
            return [Cap(clause_id=clause.id, quote=quote, sku=sku, max_amount=min(distinct))]
        else:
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
    per_invoice = PER_INVOICE.search(body) and not OF_A_UNIT.search(body)
    if price <= 0 or per_invoice or ADJUSTMENT.search(body) or not PRICE_WORDS.search(body):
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
    names = set()
    for found in ANY_FEE.finditer(body):
        words = found[1].lower().split()
        while words and words[0] in NOT_PART_OF_A_NAME:
            words.pop(0)
        if len(words) > 1:
            names.add(" ".join(words))
    return names.pop() if len(names) == 1 else None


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


def _unaccounted(clause: Clause, body: str, rules: list[Rule]) -> str | None:
    """Why the rules do not cover what the clause says about money, or None if they do."""
    text = " ".join(body.split())
    # the condition may sit in a qualifying sentence that was left out of the body
    if CONDITION.search(" ".join(clause.text.split())):
        return "The term holds only under a condition."
    money: set[Decimal] = set()
    percents: set[Decimal] = set()
    floors: set[Decimal] = set()
    for rule in rules:
        match rule:
            case FixedPrice():
                money.add(rule.unit_price)
            case VolumeTier():
                money.update(t.unit_price for t in rule.tiers)
                floors.update(t.min_quantity for t in rule.tiers)
            case Discount():
                percents.add(rule.percent)
                money.add(rule.min_goods_subtotal)
            case Cap():
                money.add(rule.max_amount)
            case Surcharge():
                money.update([rule.max_amount] if rule.max_amount else [])
                percents.update([rule.max_percent_of_goods] if rule.max_percent_of_goods else [])
            case Freight():
                money.add(rule.max_amount)
                money.update(
                    [rule.free_from_goods_subtotal] if rule.free_from_goods_subtotal else []
                )
    if any(value not in money for value, _, _ in _amounts(text)):
        return "An amount in the clause is not explained by the term read from it."
    priced = any(isinstance(r, FixedPrice | VolumeTier) for r in rules)
    # an item's name may hold a percentage, as in "Ethanol 70%", so only a moving one counts
    if priced or any(isinstance(r, Cap) for r in rules):
        unexplained = ADJUSTMENT.search(text) is not None
    else:
        unexplained = any(_number(p) not in percents for p in PERCENT.findall(text))
    if unexplained:
        return "A percentage in the clause is not explained by the term read from it."
    if priced:
        bare = MONEY.sub(" ", text)
        breaks = {
            _number(found[1]) + offset
            for cue, offset in QUANTITY_CUES
            for found in cue.finditer(bare)
        }
        if breaks - floors:
            return "A quantity break in the clause is not explained by the price read from it."
    return None


def _rules(clause: Clause) -> list[Rule]:
    text = " ".join(clause.text.split())
    # line breaks separate the rows of a price list, so keep them for the tier reader
    lined = "\n".join(" ".join(line.split()) for line in clause.text.splitlines())
    sentences = _sentences(text)

    exclusion = FEE_EXCLUSION.search(text)
    # "no carriage charge unless ..." is a freight term, and one with a figure sets a limit
    if exclusion and not re.search(CARRIAGE, exclusion[0], re.I) and not MONEY.search(text):
        return [FeeExclusion(clause_id=clause.id, quote=_quote(text, sentences, FEE_EXCLUSION))]
    if NOT_A_PRICE_TERM.search(clause.heading):
        return []

    kept = [
        s
        for s in sentences
        if not (
            NOT_A_PRICE_TERM.search(s.text)
            and not STATES_PRICE.search(s.text)
            and not CODE.search(s.text)
        )
        # a qualification that carries a figure is part of the term
        and not (CAVEAT.search(s.text) and not MONEY.search(s.text) and not PERCENT.search(s.text))
        and not (SUPERSESSION.search(s.text) and not MONEY.search(s.text))
    ]
    if not kept:
        return []
    start, end = kept[0].start, kept[-1].end
    body = text[start:end]
    kept = [Sentence(s.start - start, s.end - start, s.text) for s in kept]
    rules = _terms(clause, body, lined, kept)
    if not rules:
        if (MONEY.search(body) or PERCENT.search(body)) and MONEY_TERM.search(body):
            affects = "freight" if FREIGHT.search(body) else "surcharge"
            if DISCOUNT.search(body):
                affects = "discount"
            return _ambiguous(clause, body, cast(Affects, affects), "The figure cannot be read.")
        return rules
    rules = _for_each_item(clause, body, rules)
    if isinstance(rules[0], AmbiguousTerm):
        return rules
    if hedged := [rule for rule in rules if _hedged(rule)]:
        return [doubt for rule in hedged for doubt in _left_open(clause, rule)]
    if reason := _unaccounted(clause, body, rules):
        affects, sku = slot(rules[0])
        return _ambiguous(clause, body, cast(Affects, affects), reason, sku)
    return rules


def _hedged(rule: Rule) -> bool:
    if isinstance(rule, Discount) and MAY_DISCOUNT.search(rule.quote):
        return True
    return HEDGED.search(rule.quote) is not None


def _left_open(clause: Clause, rule: Rule) -> list[Rule]:
    affects, key = slot(rule)
    sku = key if affects in ("price", "cap") else None
    reason = "The term is discretionary or approximate."
    return _ambiguous(clause, rule.quote, cast(Affects, affects), reason, sku)


def _for_each_item(clause: Clause, body: str, rules: list[Rule]) -> list[Rule]:
    """A clause naming several items either prices each of them or cannot be read."""
    first = rules[0]
    own = {clause.contract_id, clause.document_id}
    skus = list(
        dict.fromkeys(
            str(c)
            for c in CODE.findall(body)
            if c not in own and (any(x.isdigit() for x in c) or c.count("-") >= 2)
        )
    )
    if len(skus) < 2 or not isinstance(first, FixedPrice | VolumeTier | Cap | AmbiguousTerm):
        return rules
    listed = CODE_LIST.search(body)
    shared = listed is not None and all(sku in listed[0] for sku in skus)
    if isinstance(first, FixedPrice) and shared and "each" in body.lower():
        return [first.model_copy(update={"sku": sku}) for sku in skus]
    affects = "cap" if slot(first)[0] == "cap" else "price"
    return [
        rule
        for sku in skus
        for rule in _ambiguous(
            clause, body, cast(Affects, affects), "The clause covers several items.", sku
        )
    ]


def _terms(clause: Clause, body: str, lined: str, kept: list[Sentence]) -> list[Rule]:
    sku = _sku(clause, body)
    if sku:
        if "\n" in lined and (tiers := _listed_tiers(lined)):
            quote = _quote(body, kept, MONEY)
            return [VolumeTier(clause_id=clause.id, quote=quote, sku=sku, tiers=tiers)]
        rules = _item_rules(clause, body, kept, sku)
        if rules is not None:
            return rules
    if DISCOUNT.search(body):
        return _discount(clause, body, kept)
    name = _fee_name(body, kept)
    if name and not FREIGHT.search(name):
        return _surcharge(clause, body, kept, name)
    if NO_FREIGHT.search(body) or (
        FREIGHT.search(body) and (MONEY.search(body) or CHARGING.search(body))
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
