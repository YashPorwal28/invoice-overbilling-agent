"""Which purchase order an invoice belongs to, when the one it cites does not fit."""

from collections import Counter, defaultdict
from decimal import Decimal

from overbilling.engine import normalise_name
from overbilling.models import (
    Delivery,
    Invoice,
    InvoiceLine,
    LineKind,
    PastInvoice,
    PurchaseOrder,
)


def billed_quantities(invoice: Invoice) -> dict[str, Decimal]:
    billed: defaultdict[str, Decimal] = defaultdict(Decimal)
    for line in invoice.lines:
        if line.kind is LineKind.GOODS and line.sku:
            billed[line.sku] += line.quantity
    return dict(billed)


def carries(order: PurchaseOrder, billed: dict[str, Decimal]) -> bool:
    return billed.keys() <= {line.sku for line in order.lines}


def rebilled(invoice: Invoice, past_invoices: list[PastInvoice]) -> bool:
    """Whether the supplier has billed these goods for this total before, on any order."""

    def goods(lines: list[InvoiceLine]) -> Counter[tuple[object, ...]]:
        return Counter(
            (x.sku or normalise_name(x.description), x.quantity, x.unit_price, x.amount)
            for x in lines
            if x.kind is LineKind.GOODS
        )

    return any(
        past.total == invoice.total and goods(past.lines) == goods(invoice.lines)
        for past in past_invoices
    )


def order_fits(
    invoice: Invoice,
    orders: list[PurchaseOrder],
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
) -> dict[str, tuple[bool, int, bool]]:
    """The supplier's orders that delivered every billed item by the invoice date.

    Each scores whether every item still has something unbilled, then how many ordered
    quantities equal the billed ones, then whether what is unbilled covers the invoice.
    """
    billed = billed_quantities(invoice)
    fits = {}
    for order in orders:
        if not carries(order, billed):
            continue
        left: defaultdict[str, Decimal] = defaultdict(Decimal)
        for delivery in deliveries:
            in_time = delivery.delivered_on <= invoice.invoice_date
            if delivery.purchase_order_id == order.id and in_time:
                for item in delivery.lines:
                    left[item.sku] += item.quantity
        if not all(left[sku] > 0 for sku in billed):
            continue
        for past in past_invoices:
            if past.purchase_order_id == order.id:
                for line in past.lines:
                    if line.sku:
                        left[line.sku] -= line.quantity
        ordered: defaultdict[str, Decimal] = defaultdict(Decimal)
        for order_line in order.lines:
            ordered[order_line.sku] += order_line.quantity
        fits[order.id] = (
            all(left[sku] > 0 for sku in billed),
            sum(ordered[sku] == quantity for sku, quantity in billed.items()),
            all(left[sku] >= quantity for sku, quantity in billed.items()),
        )
    return fits


def best_order(fits: dict[str, tuple[bool, int, bool]]) -> str | None:
    """The one order that fits best, unless it falls short where another one would cover."""
    top = max(fits.values(), default=None)
    best = [key for key, score in fits.items() if score == top]
    if len(best) != 1:
        return None
    covered = fits[best[0]][2]
    if not covered and any(covers for _, _, covers in fits.values()):
        return None
    return best[0]


def replacement_order(
    invoice: Invoice,
    cited: PurchaseOrder | None,
    duplicate: bool,
    orders: list[PurchaseOrder],
    deliveries: list[Delivery],
    past_invoices: list[PastInvoice],
) -> str | None:
    """The one order to check against instead of the cited one, if there is one."""
    billed = billed_quantities(invoice)
    if not billed or duplicate or (cited and carries(cited, billed)):
        return None
    if rebilled(invoice, past_invoices):
        return None
    # an order that delivered short can still be the one: the shortfall is then a finding
    return best_order(order_fits(invoice, orders, deliveries, past_invoices))
