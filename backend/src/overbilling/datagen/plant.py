"""Put one known error into a correct invoice."""

from decimal import ROUND_HALF_UP, Decimal
from random import Random

from overbilling.datagen.terms import (
    CENT,
    available,
    goods_total,
    in_force,
    money,
    percent_of,
    price_at,
    price_rule,
    tiers_of,
    with_lines,
)
from overbilling.models import (
    AmbiguousTerm,
    Cap,
    Clause,
    Delivery,
    Discount,
    ErrorType,
    FixedPrice,
    Freight,
    Invoice,
    InvoiceLine,
    LineKind,
    PastInvoice,
    PlantedError,
    PurchaseOrder,
    Rule,
    Surcharge,
    VolumeTier,
)

UNLISTED_FEES = [
    "Pallet handling",
    "Administration fee",
    "Order processing fee",
    "Rush processing",
    "Documentation charge",
    "Account service fee",
]


def plant(
    invoice: Invoice,
    error_type: ErrorType,
    rules: list[Rule],
    clauses: dict[str, Clause],
    order: PurchaseOrder,
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
    rng: Random,
) -> tuple[Invoice, PlantedError] | None:
    """Return the invoice with exactly this error added, or None if the terms allow no such error.

    The input is taken to be correct apart from errors planted earlier on other lines.
    """
    terms = in_force(rules, clauses, invoice.invoice_date)
    match error_type:
        case ErrorType.WRONG_UNIT_PRICE | ErrorType.MISSED_VOLUME_TIER | ErrorType.EXPIRED_RATE:
            return _wrong_price(invoice, error_type, rules, clauses, terms, rng)
        case ErrorType.QUANTITY_ABOVE_DELIVERY:
            return _extra_quantity(invoice, terms, order, deliveries, past_invoices, rng)
        case ErrorType.OVER_CAP:
            return _over_cap(invoice, terms, order, deliveries, past_invoices, rng)
        case ErrorType.MISSED_DISCOUNT:
            return _missed_discount(invoice, terms, rng)
        case ErrorType.UNAUTHORISED_FEE:
            return _fee(invoice, terms, rng)
        case ErrorType.ARITHMETIC_ERROR:
            return _arithmetic(invoice, terms, rng)
        case ErrorType.DUPLICATE_INVOICE:
            return _duplicate(invoice, order, deliveries, past_invoices, rng)


def _result(
    before: Invoice, after: Invoice, error_type: ErrorType, line_no: int | None, overbilled: Decimal
) -> tuple[Invoice, PlantedError] | None:
    if overbilled <= CENT or after.subtotal <= before.subtotal:
        return None
    return after, PlantedError(error_type=error_type, line_no=line_no, overbilled=overbilled)


def _goods(invoice: Invoice, terms: dict[str, Rule]) -> list[tuple[int, InvoiceLine]]:
    """Goods lines that are still priced and added up correctly."""
    correct = []
    for i, line in enumerate(invoice.lines):
        if line.kind is not LineKind.GOODS or line.sku is None:
            continue
        rule = price_rule(terms, line.sku)
        if (
            rule
            and line.unit_price == price_at(rule, line.quantity)
            and line.amount == money(line.quantity * line.unit_price)
        ):
            correct.append((i, line))
    return correct


def _replace_goods(
    invoice: Invoice, terms: dict[str, Rule], index: int, line: InvoiceLine
) -> Invoice | None:
    """Swap a goods line, recomputing the contract discount the way the supplier would.

    Other charges stay as they were, also when the billed goods now pass a discount or
    free-freight threshold: those depend on the goods actually owed. None if the invoice
    carries a percentage surcharge, which would follow the billed goods and be a second
    error.
    """
    lines = list(invoice.lines)
    old_goods = goods_total(lines)
    lines[index] = line
    new_goods = goods_total(lines)
    for other in lines:
        fee = terms.get(f"surcharge:{other.description.lower()}")
        if (
            other.kind is LineKind.FEE
            and isinstance(fee, Surcharge)
            and fee.max_percent_of_goods is not None
        ):
            return None

    discount = terms.get("discount")
    if isinstance(discount, Discount):
        for i, other in enumerate(lines):
            if other.kind is LineKind.DISCOUNT and other.amount == -percent_of(
                old_goods, discount.percent
            ):
                amount = -percent_of(new_goods, discount.percent)
                lines[i] = other.model_copy(update={"unit_price": amount, "amount": amount})
    return with_lines(invoice, lines)


def _owes_past_a_threshold(
    invoice: Invoice, terms: dict[str, Rule], line: InvoiceLine, owed: Decimal
) -> bool:
    """Whether owing this much for the line, more than was billed, changes another charge.

    Possible when the invoice billed only part of what was delivered.
    """
    before = goods_total(invoice.lines)
    after = before - line.amount + owed
    discount, freight = terms.get("discount"), terms.get("freight")
    limits = []
    if isinstance(discount, Discount):
        limits.append(discount.min_goods_subtotal)
    if isinstance(freight, Freight) and freight.free_from_goods_subtotal is not None:
        limits.append(freight.free_from_goods_subtotal)
    return any(before < limit <= after for limit in limits)


def _wrong_price(
    invoice: Invoice,
    error_type: ErrorType,
    rules: list[Rule],
    clauses: dict[str, Clause],
    terms: dict[str, Rule],
    rng: Random,
) -> tuple[Invoice, PlantedError] | None:
    options: list[tuple[int, InvoiceLine, Decimal]] = []
    for index, line in _goods(invoice, terms):
        assert line.sku is not None
        current = price_rule(terms, line.sku)
        assert current is not None
        history = [r for r in rules if isinstance(r, FixedPrice | VolumeTier) and r.sku == line.sku]
        known = {price for r in history for _, price in tiers_of(r)}
        expired = {
            price
            for r in history
            if r != current and clauses[r.clause_id].effective_from <= invoice.invoice_date
            for _, price in tiers_of(r)
        } - {price for _, price in tiers_of(current)}

        if error_type is ErrorType.EXPIRED_RATE:
            prices = sorted(p for p in expired if p > line.unit_price)
        elif error_type is ErrorType.MISSED_VOLUME_TIER:
            prices = sorted(
                p
                for floor, p in tiers_of(current)
                if floor <= line.quantity and p > line.unit_price
            )
        else:
            step = Decimal("0.0001") if line.unit_price < 1 else CENT
            raised = {
                (line.unit_price * factor).quantize(step, rounding=ROUND_HALF_UP)
                for factor in map(Decimal, ("1.04", "1.07", "1.09", "1.12", "1.16"))
            }
            prices = sorted(raised - known)
        options += [(index, line, p) for p in prices]

    rng.shuffle(options)
    for index, line, price in options:
        amount = money(line.quantity * price)
        changed = line.model_copy(update={"unit_price": price, "amount": amount})
        after = _replace_goods(invoice, terms, index, changed)
        cap = terms.get(f"cap:{line.sku}")
        if after is None or (isinstance(cap, Cap) and amount > cap.max_amount):
            continue
        return _result(invoice, after, error_type, line.line_no, amount - line.amount)
    return None


def _extra_quantity(
    invoice: Invoice,
    terms: dict[str, Rule],
    order: PurchaseOrder,
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
    rng: Random,
) -> tuple[Invoice, PlantedError] | None:
    lines = _goods(invoice, terms)
    rng.shuffle(lines)
    for index, line in lines:
        assert line.sku is not None
        rule = price_rule(terms, line.sku)
        assert rule is not None
        delivered = available(line.sku, order.id, deliveries, past_invoices)
        if delivered <= 0 or _owes_past_a_threshold(
            invoice, terms, line, money(delivered * line.unit_price)
        ):
            continue
        for share in rng.sample(["0.5", "0.3", "0.2", "0.1"], 4):
            extra = max(Decimal(1), (delivered * Decimal(share)).to_integral_value())
            quantity = max(delivered, line.quantity) + extra
            amount = money(quantity * line.unit_price)
            cap = terms.get(f"cap:{line.sku}")
            if price_at(rule, quantity) != line.unit_price or price_at(rule, delivered) != (
                line.unit_price
            ):
                continue
            if isinstance(cap, Cap) and amount > cap.max_amount:
                continue
            changed = line.model_copy(update={"quantity": quantity, "amount": amount})
            after = _replace_goods(invoice, terms, index, changed)
            if after is None:
                continue
            over = amount - money(delivered * line.unit_price)
            return _result(invoice, after, ErrorType.QUANTITY_ABOVE_DELIVERY, line.line_no, over)
    return None


def _over_cap(
    invoice: Invoice,
    terms: dict[str, Rule],
    order: PurchaseOrder,
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
    rng: Random,
) -> tuple[Invoice, PlantedError] | None:
    """Bill everything delivered although the contract limits the charge for the SKU."""
    lines = _goods(invoice, terms)
    rng.shuffle(lines)
    for index, line in lines:
        assert line.sku is not None
        cap = terms.get(f"cap:{line.sku}")
        rule = price_rule(terms, line.sku)
        assert rule is not None
        if not isinstance(cap, Cap) or line.amount > cap.max_amount:
            continue
        quantity = available(line.sku, order.id, deliveries, past_invoices)
        amount = money(quantity * line.unit_price)
        if (
            amount <= cap.max_amount
            or price_at(rule, quantity) != line.unit_price
            or _owes_past_a_threshold(invoice, terms, line, cap.max_amount)
        ):
            continue
        changed = line.model_copy(update={"quantity": quantity, "amount": amount})
        after = _replace_goods(invoice, terms, index, changed)
        if after is None:
            continue
        return _result(invoice, after, ErrorType.OVER_CAP, line.line_no, amount - cap.max_amount)
    return None


def _missed_discount(
    invoice: Invoice, terms: dict[str, Rule], rng: Random
) -> tuple[Invoice, PlantedError] | None:
    discount = terms.get("discount")
    goods = goods_total(invoice.lines)
    if not isinstance(discount, Discount) or goods < discount.min_goods_subtotal:
        return None
    due = percent_of(goods, discount.percent)
    for i, line in enumerate(invoice.lines):
        if line.kind is not LineKind.DISCOUNT or line.amount != -due:
            continue
        lines = list(invoice.lines)
        given = Decimal("0.00")
        # Either leave the discount off or apply a smaller percentage.
        if rng.random() < 0.5 and discount.percent > 1:
            given = percent_of(goods, discount.percent - 1)
            lines[i] = line.model_copy(
                update={
                    "description": f"Discount ({discount.percent - 1}%)",
                    "unit_price": -given,
                    "amount": -given,
                }
            )
        else:
            del lines[i]
        after = with_lines(invoice, lines)
        return _result(invoice, after, ErrorType.MISSED_DISCOUNT, None, due - given)
    return None


def _fee(
    invoice: Invoice, terms: dict[str, Rule], rng: Random
) -> tuple[Invoice, PlantedError] | None:
    """Either a charge the contract does not list, or a listed one above its limit."""
    goods = goods_total(invoice.lines)
    fees = {
        x.description.lower(): (i, x) for i, x in enumerate(invoice.lines) if x.kind is LineKind.FEE
    }
    # (index of the fee to raise or None, description, new amount, excess).
    # Raised limits are entered three times so they are not swamped by the unlisted names.
    options: list[tuple[int | None, str, Decimal, Decimal]] = []

    # An open-ended surcharge clause would make any unlisted fee arguable.
    open_ended = any(
        isinstance(r, AmbiguousTerm) and r.affects == "surcharge" for r in terms.values()
    )
    if "fee_exclusion" in terms and not open_ended:
        for name in UNLISTED_FEES:
            if name.lower() not in fees and f"surcharge:{name.lower()}" not in terms:
                amount = Decimal(rng.randrange(18, 96)) + Decimal(rng.choice(["0", "0.50"]))
                options.append((None, name, money(amount), money(amount)))

    for key, rule in terms.items():
        if not isinstance(rule, Surcharge):
            continue
        name = key.removeprefix("surcharge:")
        limit = (
            percent_of(goods, rule.max_percent_of_goods)
            if rule.max_percent_of_goods is not None
            else rule.max_amount
        )
        assert limit is not None
        amount = money(limit * Decimal(rng.choice(["1.25", "1.4", "1.6"])))
        index = fees[name][0] if name in fees else None
        already = fees[name][1].amount if name in fees else Decimal(0)
        # A charge that is not on the invoice yet would be partly allowed, so only raise one.
        if index is not None and already <= limit:
            options += [(index, name.capitalize(), amount, amount - limit)] * 3

    freight = terms.get("freight")
    if isinstance(freight, Freight):
        free = freight.free_from_goods_subtotal
        limit = Decimal(0) if free is not None and goods >= free else freight.max_amount
        index = fees["freight"][0] if "freight" in fees else None
        already = fees["freight"][1].amount if "freight" in fees else Decimal(0)
        base = freight.max_amount or Decimal(45)
        amount = money(limit + base * Decimal(rng.choice(["0.5", "0.8", "1"])))
        if (index is not None or not limit) and already <= limit:
            options += [(index, "Freight", amount, amount - limit)] * 3

    if not options:
        return None

    index, name, amount, excess = rng.choice(options)
    fee = InvoiceLine(
        line_no=0,
        kind=LineKind.FEE,
        description=name,
        quantity=Decimal(1),
        unit_price=amount,
        amount=amount,
    )
    lines = list(invoice.lines)
    if index is None:
        index = next((i for i, x in enumerate(lines) if x.kind is LineKind.DISCOUNT), len(lines))
        lines.insert(index, fee)
    else:
        lines[index] = fee
    after = with_lines(invoice, lines)
    return _result(invoice, after, ErrorType.UNAUTHORISED_FEE, index + 1, excess)


def _arithmetic(
    invoice: Invoice, terms: dict[str, Rule], rng: Random
) -> tuple[Invoice, PlantedError] | None:
    """Overstate either one line amount or the subtotal."""
    excess = money(Decimal(rng.choice(["9.00", "10.00", "27.00", "90.00", "100.00"])))
    candidates = [
        (i, x)
        for i, x in enumerate(invoice.lines)
        if x.kind is LineKind.GOODS and x.amount == money(x.quantity * x.unit_price)
    ]
    if candidates and rng.random() < 0.6:
        index, line = rng.choice(candidates)
        changed = line.model_copy(update={"amount": line.amount + excess})
        after = _replace_goods(invoice, terms, index, changed)
        if after is None:
            return None
        return _result(invoice, after, ErrorType.ARITHMETIC_ERROR, line.line_no, excess)
    subtotal = invoice.subtotal + excess
    tax = percent_of(subtotal, invoice.tax_rate_percent)
    after = invoice.model_copy(update={"subtotal": subtotal, "tax": tax, "total": subtotal + tax})
    return _result(invoice, after, ErrorType.ARITHMETIC_ERROR, None, excess)


def _duplicate(
    invoice: Invoice,
    order: PurchaseOrder,
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
    rng: Random,
) -> tuple[Invoice, PlantedError] | None:
    """Bill something already in the ledger again.

    Preferably the same order and lines under a new number, when the deliveries
    do not cover both; otherwise a ledger invoice resubmitted under its own number.
    """
    earlier = [p for p in past_invoices if p.invoice_date < invoice.invoice_date]
    uncovered = [
        p
        for p in earlier
        if p.purchase_order_id == order.id
        and any(
            x.sku is not None and available(x.sku, order.id, deliveries, past_invoices) < x.quantity
            for x in p.lines
            if x.kind is LineKind.GOODS
        )
    ]
    if uncovered:
        original = rng.choice(uncovered)
        number = invoice.invoice_number
    elif earlier:
        original = rng.choice(earlier)
        number = original.invoice_number
    else:
        return None
    copy = with_lines(
        invoice.model_copy(
            update={"invoice_number": number, "po_reference": original.purchase_order_id}
        ),
        original.lines,
    )
    if number == original.invoice_number and copy.total != original.total:
        return None
    return copy, PlantedError(
        error_type=ErrorType.DUPLICATE_INVOICE, line_no=None, overbilled=copy.subtotal
    )
