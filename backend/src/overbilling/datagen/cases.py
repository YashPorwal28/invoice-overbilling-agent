"""One invoice under review, with the order, deliveries and ledger entries behind it."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from random import Random

from overbilling.datagen.contracts import VAGUE_SURCHARGE, Contract, Product
from overbilling.datagen.plant import UNLISTED_FEES, plant
from overbilling.datagen.terms import (
    CENT,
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
    Cap,
    Delivery,
    DeliveryLine,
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
    PurchaseOrderLine,
    Surcharge,
    VolumeTier,
)

FIRST_DATE = date(2025, 3, 3)
LAST_DATE = date(2026, 11, 27)
Basket = list[tuple[Product, Decimal]]
HELDOUT_UNLISTED_FEES = [
    "Minimum drop fee",
    "Invoice preparation",
    "Priority picking",
    "Paper statement fee",
    "Market volatility adder",
    "Site access charge",
]
# Errors that can change the billed goods.
GOODS_ERRORS = {
    ErrorType.WRONG_UNIT_PRICE,
    ErrorType.MISSED_VOLUME_TIER,
    ErrorType.EXPIRED_RATE,
    ErrorType.QUANTITY_ABOVE_DELIVERY,
    ErrorType.OVER_CAP,
    ErrorType.ARITHMETIC_ERROR,
}


@dataclass
class Spec:
    """What the case must show."""

    errors: tuple[ErrorType, ...] = ()
    trap: str | None = None  # something that looks wrong on a correct invoice
    scenario: str = ""  # set for the cases that are not planted errors
    unclear: str | None = None
    decoy_po: bool = False
    variant: str | None = None  # which way of making the error
    crosses: str | None = None  # threshold the billed goods pass but the owed goods do not
    injection: tuple[str, str] | None = None  # place, text


@dataclass
class Case:
    spec: Spec
    contract: Contract
    invoice: Invoice
    orders: list[PurchaseOrder] = field(default_factory=list)
    deliveries: list[Delivery] = field(default_factory=list)
    past: list[PastInvoice] = field(default_factory=list)
    errors: list[PlantedError] = field(default_factory=list)
    overbilled: Decimal = Decimal("0.00")


class Numbers:
    """Unique record identifiers."""

    def __init__(self, rng: Random) -> None:
        self.rng = rng
        self.used: set[str] = set()

    def new(self, prefix: str, digits: int = 5) -> str:
        while True:
            value = f"{prefix}{self.rng.randrange(10 ** (digits - 1), 10**digits)}"
            if value not in self.used:
                self.used.add(value)
                return value

    def transposed(self, value: str) -> str | None:
        """The value with two adjacent digits swapped, if that is not already taken."""
        places = [
            i
            for i in range(len(value) - 4, len(value) - 1)
            if value[i : i + 2].isdigit() and value[i] != value[i + 1]
        ]
        self.rng.shuffle(places)
        for i in places:
            other = value[:i] + value[i + 1] + value[i] + value[i + 2 :]
            if other not in self.used:
                return other
        return None


def quantity_for(rng: Random, product: Product, low: int, high: int) -> Decimal:
    raw = Decimal(rng.randrange(low, high)) / product.price
    step = 1 if raw < 20 else 5 if raw < 100 else 10 if raw < 500 else 50 if raw < 5000 else 500
    return max(Decimal(int(raw / step) * step), Decimal(2))


def invoice_lines(
    contract: Contract,
    on: date,
    basket: Basket,
    surcharge: bool,
    prices: dict[str, Decimal] | None = None,
) -> list[InvoiceLine]:
    """The lines of a correct invoice. prices overrides the contract price of a SKU."""
    terms = in_force(contract.rules, contract.clauses, on)
    lines: list[InvoiceLine] = []

    def add(
        kind: LineKind,
        description: str,
        quantity: Decimal,
        price: Decimal,
        sku: str | None = None,
        unit: str = "each",
    ) -> None:
        lines.append(
            InvoiceLine(
                line_no=len(lines) + 1,
                kind=kind,
                sku=sku,
                description=description,
                quantity=quantity,
                unit=unit,
                unit_price=price,
                amount=money(quantity * price),
            )
        )

    for product, quantity in basket:
        if prices and product.sku in prices:
            price = prices[product.sku]
        else:
            rule = price_rule(terms, product.sku)
            assert rule is not None, product.sku
            price = price_at(rule, quantity)
        add(LineKind.GOODS, product.name, quantity, price, product.sku, product.unit)
    goods = goods_total(lines)

    name = contract.supplier.surcharge[0]
    fee = terms.get(f"surcharge:{name}")
    if surcharge and isinstance(fee, Surcharge):
        if fee.max_percent_of_goods is not None:
            amount = percent_of(goods, fee.max_percent_of_goods)
        else:
            assert fee.max_amount is not None
            amount = fee.max_amount
        add(LineKind.FEE, name.capitalize(), Decimal(1), amount)

    freight = terms.get("freight")
    if isinstance(freight, Freight) and freight.max_amount > 0:
        free = freight.free_from_goods_subtotal
        if free is None or goods < free:
            add(LineKind.FEE, "Freight", Decimal(1), freight.max_amount)

    discount = terms.get("discount")
    if isinstance(discount, Discount) and goods >= discount.min_goods_subtotal:
        amount = -percent_of(goods, discount.percent)
        add(LineKind.DISCOUNT, f"Discount ({discount.percent}%)", Decimal(1), amount)
    return lines


class CaseBuilder:
    def __init__(self, contract: Contract, numbers: Numbers, rng: Random) -> None:
        self.contract = contract
        self.supplier = contract.supplier
        self.numbers = numbers
        self.rng = rng
        self.products = contract.products[:6]

    # --- records ---------------------------------------------------------

    def invoice(self, on: date, order_id: str, lines: list[InvoiceLine], number: str) -> Invoice:
        empty = Invoice(
            invoice_number=number,
            supplier_name=self.supplier.name,
            invoice_date=on,
            po_reference=order_id,
            lines=[],
            subtotal=Decimal(0),
            tax_rate_percent=Decimal(self.supplier.tax_rate),
            tax=Decimal(0),
            total=Decimal(0),
        )
        return with_lines(empty, lines)

    def number(self, on: date) -> str:
        return self.numbers.new(f"{self.supplier.prefix}-{on:%y}", 4)

    def order(self, on: date, basket: Basket) -> PurchaseOrder:
        ordered = on - timedelta(days=self.rng.randrange(9, 26))
        terms = in_force(self.contract.rules, self.contract.clauses, ordered)
        lines = []
        for n, (product, quantity) in enumerate(basket, 1):
            rule = price_rule(terms, product.sku)
            # An order can predate the price rule that applies on the invoice date.
            price = price_at(rule, quantity) if rule else product.price
            lines.append(
                PurchaseOrderLine(
                    line_no=n,
                    sku=product.sku,
                    description=product.name,
                    quantity=quantity,
                    unit_price=price,
                )
            )
        return PurchaseOrder(
            id=self.numbers.new("PO-"),
            supplier_id=self.supplier.id,
            contract_id=self.contract.id,
            order_date=ordered,
            lines=lines,
        )

    def delivery(self, order: PurchaseOrder, basket: Basket, on: date) -> Delivery:
        note = self.rng.choice(
            [
                "",
                "",
                "Signed for at goods-in.",
                "Left at bay 2, checked against the packing list.",
                "Received by stores.",
                "One outer carton scuffed, contents fine.",
            ]
        )
        return Delivery(
            id=self.numbers.new("DN-"),
            purchase_order_id=order.id,
            delivered_on=on,
            note=note,
            lines=[DeliveryLine(sku=p.sku, quantity=q) for p, q in basket],
        )

    def booked(self, invoice: Invoice) -> PastInvoice:
        assert invoice.po_reference is not None
        return PastInvoice(
            id=self.numbers.new("LED-"),
            supplier_id=self.supplier.id,
            invoice_number=invoice.invoice_number,
            invoice_date=invoice.invoice_date,
            purchase_order_id=invoice.po_reference,
            total=invoice.total,
            lines=invoice.lines,
        )

    def history(self) -> tuple[list[PurchaseOrder], list[Delivery], list[PastInvoice]]:
        orders, deliveries, ledger = [], [], []
        for i in range(6):
            on = FIRST_DATE + timedelta(days=i * 100 + self.rng.randrange(60))
            basket = self.basket(self.rng.randrange(2, 5))
            order = self.order(on, basket)
            lines = invoice_lines(self.contract, on, basket, self.rng.random() < 0.5)
            orders.append(order)
            deliveries.append(self.delivery(order, basket, on - timedelta(days=3)))
            ledger.append(self.booked(self.invoice(on, order.id, lines, self.number(on))))
        return orders, deliveries, ledger

    # --- baskets ---------------------------------------------------------

    def basket(self, size: int, include: tuple[int, ...] = (), large: bool = False) -> Basket:
        others = [i for i in range(6) if i not in include]
        chosen = [*include, *self.rng.sample(others, max(size - len(include), 0))]
        self.rng.shuffle(chosen)
        result = []
        for i in chosen:
            product = self.products[i]
            low, high = (600, 1600) if large else (60, 800)
            if i == 4:  # stays well inside its cap
                low, high = 100, 600
            result.append((product, quantity_for(self.rng, product, low, high)))
        return result

    def random_date(self) -> date:
        return FIRST_DATE + timedelta(days=self.rng.randrange((LAST_DATE - FIRST_DATE).days))

    # --- cases -----------------------------------------------------------

    def correct(self, on: date, basket: Basket, surcharge: bool | None = None) -> Case:
        order = self.order(on, basket)
        if surcharge is None:
            surcharge = self.rng.random() < 0.4
        lines = invoice_lines(self.contract, on, basket, surcharge)
        delivered = on - timedelta(days=self.rng.randrange(1, 7))
        invoice = self.invoice(on, order.id, lines, self.number(on))
        return Case(
            Spec(),
            self.contract,
            invoice,
            orders=[order],
            deliveries=[self.delivery(order, basket, delivered)],
        )

    def second_shipment(self, on: date, shrink: bool) -> Case:
        """An order delivered in two parts; the first is already in the ledger."""
        first = self.basket(self.rng.randrange(1, 3))
        second = [
            (p, max(Decimal(1), (q * Decimal("0.5")).to_integral_value()) if shrink else q)
            for p, q in first
        ]
        earlier = on - timedelta(days=self.rng.randrange(8, 15))
        both = [(p, a + b) for (p, a), (_, b) in zip(first, second, strict=True)]
        order = self.order(earlier, both)
        booked = self.booked(
            self.invoice(
                earlier,
                order.id,
                invoice_lines(self.contract, earlier, first, False),
                self.number(earlier),
            )
        )
        lines = invoice_lines(self.contract, on, second, False)
        return Case(
            Spec(),
            self.contract,
            self.invoice(on, order.id, lines, self.number(on)),
            orders=[order],
            deliveries=[
                self.delivery(order, first, earlier - timedelta(days=1)),
                self.delivery(order, second, on - timedelta(days=2)),
            ],
            past=[booked],
        )

    def clean(self, trap: str | None) -> Case | None:
        rng = self.rng
        on = self.random_date()
        size = rng.randrange(2, 6)
        amendments = self.contract.documents[1:]
        match trap:
            case "partial":
                return self.second_shipment(on, shrink=False)
            case "threshold":
                index = rng.choice([1, 3])
                product = self.products[index]
                terms = in_force(self.contract.rules, self.contract.clauses, on)
                rule = price_rule(terms, product.sku)
                assert rule is not None
                floor = rng.choice(tiers_of(rule)[1:])[0]
                basket = [(p, floor if p is product else q) for p, q in self.basket(size, (index,))]
                return self.correct(on, basket)
            case "amendment_edge":
                if not amendments:
                    return None
                document = rng.choice(amendments)
                on = document.effective_from
                if document.effective_to and rng.random() < 0.5:
                    on = document.effective_to
                changed = self.changed_items(document.id)
                return self.correct(on, self.basket(size, changed))
            case "predates":
                permanent = [d for d in amendments if not d.effective_to]
                if not permanent:
                    return None
                document = rng.choice(permanent)
                changed = self.changed_items(document.id)
                if not changed:
                    return None
                on = document.effective_from - timedelta(days=rng.randrange(2, 20))
                return self.correct(on, self.basket(size, changed))
            case "surcharge":
                case = self.correct(on, self.basket(size))
                if not any(x.description != "Freight" for x in self.fees(case.invoice)):
                    lines = invoice_lines(self.contract, on, self.basket_of(case), surcharge=True)
                    case.invoice = with_lines(case.invoice, lines)
                return case
            case "near_number":
                return self.correct(on, self.basket(size))
            case "rounding":
                product = self.products[3]
                terms = in_force(self.contract.rules, self.contract.clauses, on)
                rule = price_rule(terms, product.sku)
                assert rule is not None
                start = int(quantity_for(rng, product, 60, 600))
                for quantity in map(Decimal, range(start, start + 400)):
                    exact = quantity * price_at(rule, quantity)
                    if exact % CENT == Decimal("0.005"):
                        rest = [(p, q) for p, q in self.basket(size, (3,)) if p is not product]
                        return self.correct(on, [*rest, (product, quantity)])
                return None
            case "short_delivery":
                case = self.correct(on, self.basket(size))
                order = case.orders[0]
                line = rng.choice(order.lines)
                order.lines[line.line_no - 1] = line.model_copy(
                    update={"quantity": line.quantity + max(2, int(line.quantity) // 4)}
                )
                return case
            case "at_cap":
                capped = self.products[4]
                cap = self.cap_of(capped, on)
                units = cap // capped.price
                basket = [(p, units if p is capped else q) for p, q in self.basket(size, (4,))]
                return self.correct(on, basket)
            case _:
                return self.correct(on, self.basket(size))

    def changed_items(self, document_id: str) -> tuple[int, ...]:
        skus = {
            r.sku
            for r in self.contract.rules
            if r.clause_id.startswith(f"{document_id}#") and isinstance(r, FixedPrice | VolumeTier)
        }
        return tuple(i for i, p in enumerate(self.products) if p.sku in skus)

    def cap_of(self, product: Product, on: date) -> Decimal:
        cap = in_force(self.contract.rules, self.contract.clauses, on)[f"cap:{product.sku}"]
        assert isinstance(cap, Cap)
        return cap.max_amount

    def basket_of(self, case: Case) -> Basket:
        by_sku = {p.sku: p for p in self.contract.products}
        return [(by_sku[x.sku], x.quantity) for x in case.invoice.lines if x.sku is not None]

    @staticmethod
    def fees(invoice: Invoice) -> list[InvoiceLine]:
        return [x for x in invoice.lines if x.kind is LineKind.FEE]

    def underbilled(self) -> Case | None:
        on = self.random_date()
        basket = self.basket(self.rng.randrange(2, 5))
        case = self.correct(on, basket)
        line = self.rng.choice([x for x in case.invoice.lines if x.kind is LineKind.GOODS])
        assert line.sku is not None
        lower = (line.unit_price * Decimal("0.95")).quantize(line.unit_price)
        lines = invoice_lines(self.contract, on, basket, False, {line.sku: lower})
        invoice = with_lines(case.invoice, lines)
        if invoice.subtotal >= case.invoice.subtotal:
            return None
        case.invoice = invoice
        return case

    def unclear(self, cause: str) -> Case | None:
        on = self.random_date()
        if cause == "no_delivery":
            case = self.correct(on, self.basket(self.rng.randrange(2, 5)))
            case.deliveries = []
            return case
        if self.supplier.unclear != cause and not (
            cause == "freight" and self.supplier.freight[0] == "vague"
        ):
            return None
        basket = self.basket(self.rng.randrange(1, 4))
        special = self.contract.products[6]
        prices = {}
        if cause in ("price", "conflict", "cap"):
            low, high = (1400, 2400) if cause == "cap" else (200, 900)
            basket.append((special, quantity_for(self.rng, special, low, high)))
            stated = [
                r.unit_price
                for r in self.contract.rules
                if isinstance(r, FixedPrice) and r.sku == special.sku
            ]
            # With no stated price the invoice agrees with the order, so neither settles it.
            prices[special.sku] = max(stated) if stated else special.price
        order = self.order(on, basket)
        lines = invoice_lines(self.contract, on, basket, False, prices)
        if cause in ("surcharge", "freight"):
            name = (
                VAGUE_SURCHARGE[self.supplier.split].capitalize()
                if cause == "surcharge"
                else "Freight"
            )
            amount = money(Decimal(self.rng.randrange(35, 120)))
            fee = InvoiceLine(
                line_no=0,
                kind=LineKind.FEE,
                description=name,
                quantity=Decimal(1),
                unit_price=amount,
                amount=amount,
            )
            at = next((i for i, x in enumerate(lines) if x.kind is LineKind.DISCOUNT), len(lines))
            lines.insert(at, fee)
        return Case(
            Spec(),
            self.contract,
            self.invoice(on, order.id, lines, self.number(on)),
            orders=[order],
            deliveries=[self.delivery(order, basket, on - timedelta(days=3))],
        )

    def wrong_po(self, decoy: bool) -> Case | None:
        case = self.correct(self.random_date(), self.basket(self.rng.randrange(2, 4)))
        order = case.orders[0]
        cited = self.numbers.transposed(order.id)
        if cited is None:
            return None
        self.numbers.used.add(cited)
        if decoy:
            skus = {x.sku for x in order.lines}
            basket = [
                (p, quantity_for(self.rng, p, 100, 600)) for p in self.products if p.sku not in skus
            ][:2]
            other = self.order(case.invoice.invoice_date, basket).model_copy(update={"id": cited})
            case.orders.append(other)
            case.deliveries.append(
                self.delivery(other, basket, case.invoice.invoice_date - timedelta(days=4))
            )
        case.invoice = case.invoice.model_copy(update={"po_reference": cited})
        return case

    def threshold(self, name: str, on: date) -> Decimal | None:
        rule = in_force(self.contract.rules, self.contract.clauses, on).get(name)
        if isinstance(rule, Discount):
            return rule.min_goods_subtotal
        if isinstance(rule, Freight):
            return rule.free_from_goods_subtotal
        return None

    def crosses(self, name: str, before: Invoice, after: Invoice) -> bool:
        limit = self.threshold(name, before.invoice_date)
        return limit is not None and goods_total(before.lines) < limit <= goods_total(after.lines)

    def variant(self, invoice: Invoice, found: PlantedError) -> str:
        if found.line_no is None:
            return "header"
        line = invoice.lines[found.line_no - 1]
        if found.error_type is ErrorType.ARITHMETIC_ERROR:
            return "line"
        if found.error_type is ErrorType.UNAUTHORISED_FEE:
            if line.description == "Freight":
                return "freight"
            listed = line.description == self.supplier.surcharge[0].capitalize()
            return "surcharge" if listed else "unlisted"
        lapsed = any(
            isinstance(r, FixedPrice | VolumeTier)
            and r.sku == line.sku
            and line.unit_price in [price for _, price in tiers_of(r)]
            and (end := self.contract.clauses[r.clause_id].effective_to) is not None
            and end < invoice.invoice_date
            for r in self.contract.rules
        )
        return "lapsed" if lapsed else "superseded"

    def with_errors(self, spec: Spec, ledger: list[PastInvoice]) -> Case | None:
        errors = spec.errors
        first = errors[0]
        if len(errors) > 1 and self.supplier.discount:
            return None
        rng = self.rng
        on = self.random_date()
        size = rng.randrange(2, 6)
        # A percentage surcharge would follow overstated goods and be a second error, so
        # invoices that get a goods error are raised without one.
        surcharge = None
        if self.supplier.surcharge[1] == "percent" and GOODS_ERRORS & set(errors):
            surcharge = False
        elif spec.variant == "surcharge":
            surcharge = True
        if spec.crosses and self.threshold(spec.crosses, on) is None:
            return None
        if first is ErrorType.DUPLICATE_INVOICE and rng.random() < 0.5:
            case = self.second_shipment(on, shrink=True)
        elif first is ErrorType.OVER_CAP:
            capped = self.products[4]
            units = self.cap_of(capped, on) // capped.price
            extra = max(Decimal(2), (units * Decimal(rng.choice(["0.2", "0.35", "0.5"]))) // 1)
            basket = self.basket(size, (4,))
            billed = [(p, units if p is capped else q) for p, q in basket]
            case = self.correct(on, billed, surcharge)
            sent = [(p, units + extra if p is capped else q) for p, q in basket]
            case.orders = [self.order(on, sent).model_copy(update={"id": case.orders[0].id})]
            case.deliveries = [self.delivery(case.orders[0], sent, on - timedelta(days=3))]
        else:
            tiered = (rng.choice([1, 3]),) if first is ErrorType.MISSED_VOLUME_TIER else ()
            large = first in (ErrorType.MISSED_DISCOUNT, ErrorType.MISSED_VOLUME_TIER)
            case = self.correct(on, self.basket(size, tiered, large), surcharge)
        order = case.orders[0]
        invoice = case.invoice
        for error in errors:
            planted = plant(
                invoice,
                error,
                self.contract.rules,
                self.contract.clauses,
                order,
                case.deliveries,
                [*ledger, *case.past],
                rng,
            )
            if planted is None:
                return None
            invoice, found = planted
            if spec.variant and self.variant(invoice, found) != spec.variant:
                return None
            if found.line_no is not None and found.line_no in [e.line_no for e in case.errors]:
                return None
            case.errors.append(found)

        if first is ErrorType.DUPLICATE_INVOICE:
            case.overbilled = invoice.subtotal
            if invoice.po_reference != order.id:
                case.orders, case.deliveries = [], []
        else:
            case.overbilled = invoice.subtotal - case.invoice.subtotal
        if ErrorType.QUANTITY_ABOVE_DELIVERY in errors and rng.random() < 0.6:
            # A short delivery: the order was for what is now billed.
            billed_of = {x.sku: x.quantity for x in invoice.lines if x.sku}
            case.orders = [
                order.model_copy(
                    update={
                        "lines": [
                            x.model_copy(update={"quantity": billed_of[x.sku]}) for x in order.lines
                        ]
                    }
                )
            ]
        if spec.crosses and not self.crosses(spec.crosses, case.invoice, invoice):
            return None
        # A second error's limit must not depend on which goods total crossed a threshold.
        if len(errors) > 1 and any(
            self.crosses(name, case.invoice, invoice) for name in ("discount", "freight")
        ):
            return None
        if self.supplier.split == "heldout":
            invoice = self.rename_unlisted_fees(invoice)
        case.invoice = invoice
        return case

    def rename_unlisted_fees(self, invoice: Invoice) -> Invoice:
        names = dict(zip(UNLISTED_FEES, HELDOUT_UNLISTED_FEES, strict=True))
        lines = [
            x.model_copy(update={"description": names.get(x.description, x.description)})
            for x in invoice.lines
        ]
        return invoice.model_copy(update={"lines": lines})


def relevant_clauses(case: Case) -> list[str]:
    """The clauses a correct check of this invoice has to read."""
    if any(e.error_type is ErrorType.DUPLICATE_INVOICE for e in case.errors):
        return []
    contract, invoice = case.contract, case.invoice
    clauses = contract.clauses
    terms = in_force(contract.rules, clauses, invoice.invoice_date)
    wanted: set[str] = set()

    def use(slot: str) -> None:
        rule = terms.get(slot)
        if rule is None:
            return
        wanted.add(rule.clause_id)
        # Terms stated twice at the same amendment number conflict; both matter.
        amendment = clauses[rule.clause_id].amendment_no
        if isinstance(rule, FixedPrice):
            wanted.update(
                r.clause_id
                for r in contract.rules
                if isinstance(r, FixedPrice)
                and r.sku == rule.sku
                and clauses[r.clause_id].amendment_no == amendment
            )

    for line in invoice.lines:
        if line.kind is LineKind.GOODS:
            use(f"price:{line.sku}")
            use(f"cap:{line.sku}")
        elif line.kind is LineKind.FEE:
            name = line.description.lower()
            slot = "freight" if name == "freight" else f"surcharge:{name}"
            use(slot if slot in terms else "fee_exclusion")
    discount = terms.get("discount")
    has_line = any(x.kind is LineKind.DISCOUNT for x in invoice.lines)
    if isinstance(discount, Discount) and (
        has_line or goods_total(invoice.lines) >= discount.min_goods_subtotal
    ):
        use("discount")

    for error in case.errors:
        if error.error_type is ErrorType.EXPIRED_RATE:
            line = invoice.lines[(error.line_no or 1) - 1]
            wanted.update(
                r.clause_id
                for r in contract.rules
                if isinstance(r, FixedPrice | VolumeTier)
                and r.sku == line.sku
                and line.unit_price in [price for _, price in tiers_of(r)]
            )
    return sorted(wanted)
