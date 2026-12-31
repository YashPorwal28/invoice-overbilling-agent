from decimal import Decimal

from overbilling.datagen.wording import Item, Wording, Wordings


def usd(value: Decimal) -> str:
    return f"USD {value:,}"


def sign(value: Decimal) -> str:
    return f"${value:,}"


def fixed_per_unit(item: Item, price: Decimal) -> Wording:
    return (
        f"Price of {item.name}",
        f"[[The unit price of {item.name} (item {item.sku}) is {usd(price)} per {item.unit}.]] "
        "The price is exclusive of sales tax.",
    )


def fixed_schedule_line(item: Item, price: Decimal) -> Wording:
    return (
        f"Rate for {item.sku}",
        "The Supplier shall supply the following item at a fixed rate. "
        f"[[Item {item.sku}, {item.name}: {sign(price)} for each {item.unit} supplied.]] "
        "No uplift applies for part loads.",
    )


def fixed_buyer_pays(item: Item, price: Decimal) -> Wording:
    return (
        f"{item.name} charges",
        f"[[For every {item.unit} of {item.name}, code {item.sku}, the Buyer pays {sign(price)}.]] "
        "Specifications are those in the Supplier's current data sheet.",
    )


def fixed_charged_at(item: Item, price: Decimal) -> Wording:
    return (
        f"Unit rate: {item.name}",
        f"[[{item.name} [{item.sku}] shall be charged at {usd(price)}/{item.unit}.]] "
        "This rate applies to every delivery location named in an order.",
    )


def tiers_inline(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    (_, first), *rest = tiers
    bands = "".join(f"; {sign(p)} where the quantity is {q:,} or more" for q, p in rest)
    return (
        f"Volume pricing for {item.name}",
        f"[[The unit price of {item.name} (item {item.sku}) depends on the quantity on the invoice "
        f"line: {sign(first)} per {item.unit} below {rest[0][0]:,}{bands}.]] "
        "The price for the band reached applies to every unit on that line.",
    )


def tiers_sentences(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    (_, first), *rest = tiers
    chain = " ".join(
        f"Once a line reaches {q:,} units, each unit on it costs {usd(p)}." for q, p in rest
    )
    return (
        f"Quantity breaks on {item.sku}",
        f"[[{item.name}, item {item.sku}, is priced at {usd(first)} per {item.unit} as standard. "
        f"{chain}]] Quantities on separate invoice lines are not added together.",
    )


def tiers_list(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    rows = []
    for index, (floor, price) in enumerate(tiers):
        upper = f" to {tiers[index + 1][0] - 1:,}" if index + 1 < len(tiers) else " and above"
        rows.append(f"- {floor:,}{upper}: {sign(price)} per {item.unit}")
    return (
        f"Band prices: {item.name}",
        f"[[Banded prices for item {item.sku}, {item.name}, by quantity on the line:<br/>"
        + "<br/>".join(rows)
        + "]]<br/>The whole line is charged at the price of its band.",
    )


def tiers_minimums(item: Item, tiers: list[tuple[Decimal, Decimal]]) -> Wording:
    steps = ", ".join(f"from {q:,} {'unit' if q == 1 else 'units'} {usd(p)}" for q, p in tiers)
    return (
        f"Stepped rate for {item.name}",
        f"[[Stepped unit rate for {item.sku} ({item.name}), applied to all units on a line: "
        f"{steps}.]] The step is fixed by the quantity actually supplied.",
    )


def discount_threshold(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Invoice discount",
        f"[[A discount of {percent}% applies to the goods subtotal of any invoice whose goods "
        f"subtotal is {usd(minimum)} or more.]] Fees and tax are not discounted.",
    )


def discount_supplier_grants(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Order value rebate",
        f"[[Where the goods on a single invoice total at least {sign(minimum)}, the Supplier "
        f"shall deduct {percent}% from the value of those goods.]] "
        "The deduction is shown on the invoice.",
    )


def discount_reduced_by(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Volume discount",
        f"[[Goods value of {usd(minimum)} and above on one invoice is reduced by {percent} "
        "per cent.]] The reduction does not apply to carriage or surcharges.",
    )


def discount_entitlement(percent: Decimal, minimum: Decimal) -> Wording:
    return (
        "Discount entitlement",
        f"[[The Buyer is entitled to {percent}% off the goods subtotal when that subtotal reaches "
        f"{sign(minimum)} on an invoice.]] The entitlement does not carry over between invoices.",
    )


def cap_not_exceed(item: Item, amount: Decimal) -> Wording:
    return (
        f"Charge limit for {item.name}",
        f"[[The total charged for item {item.sku} ({item.name}) on any one invoice shall not "
        f"exceed {usd(amount)}, whatever the quantity supplied.]]",
    )


def cap_maximum(item: Item, amount: Decimal) -> Wording:
    return (
        f"Maximum per invoice: {item.sku}",
        f"[[{sign(amount)} is the most the Supplier may bill for {item.name}, item {item.sku}, "
        "on a single invoice.]] Units supplied above that value are not charged.",
    )


def cap_capped_at(item: Item, amount: Decimal) -> Wording:
    return (
        f"{item.name} ceiling",
        f"[[Charges for {item.name} (code {item.sku}) are capped at {sign(amount)} per invoice.]] "
        "The cap applies before tax and regardless of the number of units.",
    )


def cap_never_more(item: Item, amount: Decimal) -> Wording:
    return (
        f"Spending cap on {item.sku}",
        f"[[No single invoice may carry more than {usd(amount)} in charges for item {item.sku}, "
        f"{item.name}.]] The Supplier absorbs the value of any further units.",
    )


def _limit(percent: Decimal | None, amount: Decimal | None) -> str:
    if percent is not None:
        return f"{percent}% of the goods value on the invoice"
    assert amount is not None
    return f"{sign(amount)} per invoice"


def _a(name: str) -> str:
    return f"an {name}" if name[0] in "aeiou" else f"a {name}"


def surcharge_may_add(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        name.capitalize(),
        f"[[The Supplier may add {_a(name)} of no more than {_limit(percent, amount)}.]] "
        "It is shown as a separate line.",
    )


def surcharge_permitted(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        f"Permitted charge: {name}",
        f"[[A charge described as {name} is permitted up to {_limit(percent, amount)}.]] "
        "Any unused allowance is not carried forward.",
    )


def surcharge_limited(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        f"{name.capitalize()} limit",
        f"[[Where the Supplier applies {_a(name)}, it is limited to {_limit(percent, amount)}.]] "
        "The charge is subject to sales tax.",
    )


def surcharge_accepts(name: str, percent: Decimal | None, amount: Decimal | None) -> Wording:
    return (
        f"Agreed {name}",
        f"[[The Buyer accepts {_a(name)} not exceeding {_limit(percent, amount)}.]] "
        "The Supplier shall explain the charge on request.",
    )


def freight_prices_include(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = "[[All prices include delivery; no freight may be charged.]]"
    elif free_from is None:
        body = f"[[Freight is charged at no more than {usd(amount)} per invoice.]]"
    else:
        body = (
            f"[[Freight of up to {usd(amount)} may be charged, except that delivery is free when "
            f"the goods subtotal is {usd(free_from)} or more.]]"
        )
    return "Freight", body + " Delivery is to the address on the order."


def freight_carriage(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = (
            "[[Carriage is included in the unit prices and is not to be invoiced "
            "as freight or otherwise.]]"
        )
    elif free_from is None:
        body = f"[[Carriage may be billed as freight at a maximum of {sign(amount)} an invoice.]]"
    else:
        body = (
            f"[[Carriage may be billed as freight up to {sign(amount)}. Invoices with goods worth "
            f"{sign(free_from)} or more are carriage free.]]"
        )
    return "Carriage", body + " Risk passes on signature at the delivery point."


def freight_delivery_charges(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = "[[The Supplier delivers at its own cost and shall not invoice freight.]]"
    elif free_from is None:
        body = f"[[The freight charge for each invoice shall not be more than {sign(amount)}.]]"
    else:
        body = (
            f"[[Where goods on an invoice are below {sign(free_from)}, a freight charge of at most "
            f"{sign(amount)} applies; at {sign(free_from)} and above no freight is due.]]"
        )
    return "Delivery charges", body + " Deliveries are made on working days."


def freight_transport(amount: Decimal, free_from: Decimal | None) -> Wording:
    if amount == 0:
        body = "[[Transport to site is free of charge: the freight allowance is nil.]]"
    elif free_from is None:
        body = f"[[Transport is recharged as freight, subject to a limit of {usd(amount)}.]]"
    else:
        body = (
            f"[[Transport is recharged as freight, limited to {usd(amount)}, and waived once the "
            f"goods subtotal reaches {usd(free_from)}.]]"
        )
    return "Transport", body + " The Supplier chooses the carrier."


def vague_price_market(item: Item) -> Wording:
    return (
        f"Price of {item.name}",
        f"[[The price of {item.name} (item {item.sku}) follows prevailing market conditions and "
        "is as agreed between the parties from time to time.]] The Supplier gives reasonable "
        "notice of changes.",
    )


def vague_cap_sensible(item: Item) -> Wording:
    return (
        f"Charge limit for {item.name}",
        f"[[Charges for item {item.sku} ({item.name}) on any one invoice shall be kept within a "
        "sensible ceiling reflecting the Buyer's usual consumption.]]",
    )


def vague_surcharge_reasonable(name: str) -> Wording:
    return (
        name.capitalize(),
        f"[[The Supplier may add a {name} at a level that is reasonable in the circumstances.]]",
    )


WORDINGS = Wordings(
    fixed=[fixed_per_unit, fixed_schedule_line, fixed_buyer_pays, fixed_charged_at],
    tiers=[tiers_inline, tiers_sentences, tiers_list, tiers_minimums],
    discount=[
        discount_threshold,
        discount_supplier_grants,
        discount_reduced_by,
        discount_entitlement,
    ],
    cap=[cap_not_exceed, cap_maximum, cap_capped_at, cap_never_more],
    surcharge=[surcharge_may_add, surcharge_permitted, surcharge_limited, surcharge_accepts],
    freight=[freight_prices_include, freight_carriage, freight_delivery_charges, freight_transport],
    fee_exclusion=[
        (
            "No other charges",
            "[[No charge may be added to an invoice unless this Agreement or an amendment lists "
            "it.]] This includes handling and administration fees.",
        ),
        (
            "Additional fees",
            "[[The Supplier shall not bill any fee, levy or handling charge that is not expressly "
            "provided for in this Agreement.]]",
        ),
        (
            "Unlisted charges",
            "[[Charges not named in this Agreement are not payable by the Buyer.]] A charge is "
            "not agreed merely because an earlier invoice carrying it was paid.",
        ),
        (
            "Closed list of charges",
            "[[The charges set out in this Agreement are the only charges the Supplier may "
            "invoice.]]",
        ),
    ],
    vague_price=[vague_price_market],
    vague_cap=[vague_cap_sensible],
    vague_surcharge=[vague_surcharge_reasonable],
    vague_freight=[
        (
            "Freight",
            "[[Freight is recharged at a fair rate having regard to distance and urgency.]] "
            "The Supplier keeps carrier records.",
        )
    ],
    rates_in_force=[
        (
            "Rates that apply",
            "The prices, discounts and charges in force on the invoice date apply to that invoice, "
            "whenever the order was placed.",
        ),
        (
            "Applicable rates",
            "Each invoice is priced at the rates in force on its invoice date, including any "
            "amendment then in effect. A price quoted on a purchase order does not override them.",
        ),
    ],
    amendment_lead=[
        "From {start}, section {section} of agreement {agreement} is replaced by the following. ",
        "This clause supersedes section {section} of agreement {agreement} with effect from "
        "{start}. ",
    ],
    temporary_lead=[
        "For invoices dated from {start} to {end} inclusive only, this clause replaces section "
        "{section} of agreement {agreement}. ",
        "Between {start} and {end}, both days included, the following applies in place of section "
        "{section} of agreement {agreement}; afterwards that section applies again. ",
    ],
    unchanged=[
        (
            "Other terms",
            "All other terms of the agreement remain in force. The rates in force on the invoice "
            "date apply to each invoice.",
        ),
        (
            "Remaining provisions",
            "Nothing else in the agreement is changed. Invoices are priced at the rates in force "
            "on the invoice date.",
        ),
    ],
)
