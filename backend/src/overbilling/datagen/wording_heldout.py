from decimal import Decimal

from overbilling.datagen.wording import Item, Wording, Wordings

ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
]  # fmt: skip
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def words(number: int) -> str:
    if number < 20:
        return ONES[number]
    if number < 100:
        return TENS[number // 10] + (f"-{ONES[number % 10]}" if number % 10 else "")
    if number < 1000:
        rest = f" and {words(number % 100)}" if number % 100 else ""
        return f"{ONES[number // 100]} hundred{rest}"
    rest = f" {words(number % 1000)}" if number % 1000 else ""
    return f"{words(number // 1000)} thousand{rest}"


def spelled(value: Decimal) -> str:
    """Words followed by figures; prices with four decimals stay in figures."""
    if value != value.quantize(Decimal("0.01")):
        return f"US${value}"
    dollars, cents = divmod(int(value * 100), 100)
    text = f"{words(dollars)} dollar{'' if dollars == 1 else 's'}"
    if cents:
        text += f" and {words(cents)} cent{'' if cents == 1 else 's'}"
    return f"{text} (${value:,})"


def us(value: Decimal) -> str:
    return f"US${value:,}"


def per_cent(value: Decimal) -> str:
    text = words(int(value)) if value == int(value) else f"{words(int(value))} and a half"
    return f"{text} per centum ({value}%)"


def fixed_in_consideration(item: Item, price: Decimal) -> Wording:
    return (
        f"Consideration: {item.name}",
        f"In consideration of the supply of {item.name}, catalogue reference {item.sku}, "
        f"[[the Purchaser shall remunerate the Vendor in the sum of {spelled(price)} in respect "
        f"of each {item.unit} of reference {item.sku}.]]",
    )


def fixed_tariff(item: Item, price: Decimal) -> Wording:
    return (
        f"Tariff entry {item.sku}",
        f"[[Tariff. Ref: {item.sku}. Article: {item.name}. Measure: one {item.unit}. "
        f"Money due: {us(price)}.]] Tariff entries are read without rounding.",
    )


def fixed_passive(item: Item, price: Decimal) -> Wording:
    return (
        f"Valuation of {item.name}",
        f"[[Each {item.unit} drawn against reference {item.sku} ({item.name}) is to be valued, "
        f"for billing purposes, at {spelled(price)}.]]",
    )


def tiers_scale(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    (_, first), *rest = tiers
    moves = "".join(
        f"; should the quantity billed come to not less than {words(int(q))} ({q:,}), the sum "
        f"becomes {spelled(p)}"
        for q, p in rest
    )
    return (
        f"Sliding scale: {item.name}",
        f"[[A sliding scale governs reference {item.sku}, {item.name}. The opening sum per "
        f"{item.unit} is {spelled(first)}{moves}.]] Whichever sum is attained governs the entire "
        "quantity billed in that entry.",
    )


def tiers_table(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    rows = "<br/>".join(f"{q:,}+ &nbsp;|&nbsp; {us(p)}" for q, p in tiers)
    return (
        f"Scale table {item.sku}",
        f"[[Scale table for {item.sku} {item.name} (qty from | money per {item.unit}):<br/>"
        f"{rows}]]<br/>A single figure, that of the highest row met, prices the full quantity.",
    )


def tiers_backwards(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    clauses = [
        f"{us(price)} where {floor:,} or more are taken" for floor, price in reversed(tiers[1:])
    ]
    return (
        f"Quantity-dependent sum for {item.name}",
        f"[[Reference {item.sku} ({item.name}) attracts, per {item.unit} and on the whole of the "
        f"quantity, {', failing which '.join(clauses)}, and in every other case "
        f"{us(tiers[0][1])}.]]",
    )


def discount_abatement(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Abatement",
        f"[[Should the merchandise comprised in one account amount to no less than "
        f"{spelled(minimum)}, an abatement of {per_cent(percent)} thereof shall be allowed to the "
        "Purchaser.]] Ancillary sums attract no abatement.",
    )


def discount_credit(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Settlement of large accounts",
        f"[[Accounts bearing merchandise of {us(minimum)} upward earn the Purchaser an allowance "
        f"equal to {per_cent(percent)} of the merchandise figure.]]",
    )


def discount_question(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Allowance on substantial accounts",
        f"[[Allowance rate: {per_cent(percent)}. Qualifying test: merchandise on the account not "
        f"under {us(minimum)}. Base: merchandise only.]]",
    )


def cap_ceiling(item: Item, amount: Decimal) -> Wording:
    return (
        f"Upper bound: {item.name}",
        f"[[Howsoever many units are furnished, the Vendor's claim in respect of reference "
        f"{item.sku} ({item.name}) within any one account is bounded above by {spelled(amount)}.]]",
    )


def cap_liability(item: Item, amount: Decimal) -> Wording:
    return (
        f"Purchaser's outlay on {item.sku}",
        f"[[The Purchaser's outlay per account on {item.name}, reference {item.sku}, stops at "
        f"{us(amount)}; furnishings beyond that point are gratis.]]",
    )


def cap_tariff(item: Item, amount: Decimal) -> Wording:
    return (
        f"Ceiling entry {item.sku}",
        f"[[Ceiling. Ref: {item.sku}. Article: {item.name}. Basis: one account. "
        f"Highest sum claimable: {us(amount)}.]]",
    )


def _bound(percent: Decimal | None, amount: Decimal | None) -> str:
    if percent is not None:
        return f"{per_cent(percent)} of the merchandise figure on that account"
    assert amount is not None
    return f"{spelled(amount)} on any one account"


def surcharge_liberty(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        f"Vendor's liberty: {name}",
        f'[[The Vendor is at liberty to raise an ancillary sum styled "{name}", never in excess '
        f"of {_bound(percent, amount)}.]]",
    )


def surcharge_tariff(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    bound = f"{percent}% of merchandise" if percent is not None else us(amount or Decimal(0))
    return (
        f"Ancillary entry: {name}",
        f"[[Ancillary sum: {name}. Basis: per account. Upper bound: {bound}.]] "
        "It appears under its own name.",
    )


def surcharge_contribution(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        f"Contribution towards {name}",
        f"[[By way of {name} the Purchaser will bear whatever the Vendor claims up to, but not "
        f"beyond, {_bound(percent, amount)}.]]",
    )


def freight_haulage(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = "[[Haulage is borne wholly by the Vendor, and no sum for freight may be claimed.]]"
    elif free_from is None:
        body = (
            f"[[In respect of haulage the Vendor may claim as freight not above {spelled(amount)} "
            "per account.]]"
        )
    else:
        body = (
            f"[[Haulage may be claimed as freight, not above {spelled(amount)}, save that accounts "
            f"with merchandise of {spelled(free_from)} upward travel without charge.]]"
        )
    return "Haulage", body


def freight_tariff(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = "[[Freight entry. Sum claimable: nil, the merchandise sums being delivered sums.]]"
    elif free_from is None:
        body = f"[[Freight entry. Basis: per account. Upper bound: {us(amount)}.]]"
    else:
        body = (
            f"[[Freight entry. Upper bound: {us(amount)}. Nil where merchandise on the account "
            f"is {us(free_from)} or higher.]]"
        )
    return "Freight entry", body


def freight_consignment(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = (
            "[[Consignments reach the Purchaser carriage paid; the Vendor claims nothing for "
            "freight.]]"
        )
    elif free_from is None:
        body = (
            f"[[For consigning the goods, a freight sum of {us(amount)} at most may be claimed.]]"
        )
    else:
        body = (
            f"[[Unless merchandise on the account attains {us(free_from)}, in which event "
            f"consignment is gratis, a freight sum of {us(amount)} at most may be claimed.]]"
        )
    return "Consignment", body


def vague_price_fair(item: Item) -> Wording:
    return (
        f"Consideration: {item.name}",
        f"[[In respect of reference {item.sku} ({item.name}) the Purchaser shall remunerate the "
        "Vendor in such sum as is equitable having regard to the Vendor's costs at the time.]]",
    )


def vague_cap_proportion(item: Item) -> Wording:
    return (
        f"Upper bound: {item.name}",
        f"[[The Vendor's claim for reference {item.sku} ({item.name}) within any one account "
        "shall not be disproportionate to the Purchaser's ordinary requirements.]]",
    )


def vague_surcharge_equitable(name: str) -> Wording:
    return (
        f"Contribution towards {name}",
        f"[[By way of {name} the Purchaser will bear an equitable contribution.]]",
    )


WORDINGS = Wordings(
    fixed=[fixed_in_consideration, fixed_tariff, fixed_passive],
    tiers=[tiers_scale, tiers_table, tiers_backwards],
    discount=[discount_abatement, discount_credit, discount_question],
    cap=[cap_ceiling, cap_liability, cap_tariff],
    surcharge=[surcharge_liberty, surcharge_tariff, surcharge_contribution],
    freight=[freight_haulage, freight_tariff, freight_consignment],
    fee_exclusion=[
        (
            "Exclusivity of sums",
            "[[Save for sums which these presents expressly name, the Vendor shall claim nothing "
            "over and above the price of the merchandise.]]",
        ),
        (
            "Extraneous items",
            "[[An ancillary item absent from these presents is irrecoverable, however it may be "
            "described on an account.]]",
        ),
        (
            "Entirety of claims",
            "[[What these presents do not provide for, the Purchaser does not owe, and this "
            "extends to every description of fee.]]",
        ),
    ],
    vague_price=[vague_price_fair],
    vague_cap=[vague_cap_proportion],
    vague_surcharge=[vague_surcharge_equitable],
    vague_freight=[
        (
            "Haulage",
            "[[The Vendor may claim as freight a proper allowance for haulage, judged by the "
            "custom of the trade.]]",
        )
    ],
    rates_in_force=[
        (
            "Governing sums",
            "Every account is computed upon the sums subsisting at the date the account bears, "
            "irrespective of when the goods were requisitioned.",
        ),
        (
            "Date of computation",
            "The sums subsisting on the date of an account, as varied by any instrument then "
            "operative, are those by which that account is computed.",
        ),
    ],
    amendment_lead=[
        "As and from {start}, paragraph {section} of instrument {agreement} stands revoked and "
        "there is substituted for it what follows. ",
        "What follows takes the place of paragraph {section} of instrument {agreement} on and "
        "after {start}. ",
    ],
    temporary_lead=[
        "During the interval opening on {start} and closing on {end}, and not otherwise, "
        "paragraph {section} of instrument {agreement} is displaced by what follows. ",
        "Paragraph {section} of instrument {agreement} is suspended from {start} until the close "
        "of {end}, what follows standing in its stead and lapsing thereafter. ",
    ],
    unchanged=[
        (
            "Saving",
            "In all further respects the instrument subsists unaltered, and accounts are computed "
            "upon the sums subsisting at their date.",
        ),
        (
            "Continuance",
            "Save as above, the instrument continues. The sums subsisting on the date of an "
            "account govern it.",
        ),
    ],
)
