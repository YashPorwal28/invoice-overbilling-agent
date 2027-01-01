"""The single-prompt variant: one strong-model call that does the whole check.

It is given the same records the other variants use, and its answer is graded as given.
"""

import re
from typing import Any

from overbilling.baseline import match_supplier
from overbilling.engine import normalise_name
from overbilling.evals.dataset import Dataset
from overbilling.invoice_pdf import ParsedInvoice
from overbilling.llm import prompts
from overbilling.models import Decision, ErrorType, Strict

TASK = "single_prompt"
VERSION = "single-prompt-2"
PROMPT = """\
You check one supplier invoice for a buyer, before it is paid. Decide whether it charges more than \
the contract, purchase order, delivery records and billing history allow, and by how much. All \
money is in the invoice's currency, before tax.

The case data holds the text of the invoice, every clause of the supplier's contract documents \
with their effective dates, all of the supplier's purchase orders with their deliveries, and the \
supplier's earlier invoices, already booked.

Which purchase order
- The one whose number the invoice cites, ignoring case, spaces, punctuation and a "PO" prefix.
- If no order has that number, or the cited one lacks a billed item, use another order only if it \
is the single best fit: it has every billed item, each delivered on or before the invoice date; \
prefer one whose delivered and unbilled units cover the invoice, then one whose ordered \
quantities equal the billed ones. Otherwise the order is not found.

Which terms apply
- Only clauses of the contract named on the purchase order, from documents in force on the invoice \
date (effective_from to effective_to, both inclusive; null means no end).
- Terms are: the price of an item (fixed, or volume tiers), a discount on goods, a cap on what one \
item may cost on one invoice, a named fee or surcharge, freight, and a rule that no unlisted \
charge may be added. Each is settled separately: for the same term, the highest amendment number \
in force wins (the base contract is 0). Different values at the same number are a conflict.
- A term that cannot be reduced to one number blocks that term only if its document's amendment \
number is the same as or higher than that of the clear value: a later amendment stating a clear \
value replaces an earlier vague one. A vague clause about fees does not block a fee that a clause \
of the same or a later amendment names.
- With volume tiers, all units are charged at the price of the tier the quantity reaches. The \
quantity is the units accepted on this invoice.

How to work out what is owed
- Accepted quantity of an item = units delivered on the order, less units of it billed on that \
order by earlier invoices, and never more than billed.
- If the order has no delivery record at all, the quantity cannot be checked and the check cannot \
conclude. Report no quantity_above_delivery finding and take quantities as billed for tiers and \
prices.
- For each goods line, take these steps in order, each starting from what the previous one left, \
so that no amount is counted twice: (1) arithmetic: the stated amount above quantity x unit \
price; (2) price: (billed price - contract price) x billed quantity; (3) quantity: units billed \
but not accepted, at the lower of the billed and contract price; (4) cap: what is still above the \
cap.
- Fees: allowed up to the limit of the freight or surcharge term that names them (a percentage is \
of the goods owed). Freight may be free once the goods owed reach a threshold (reaching it exactly \
counts). The excess is unauthorised; so is the whole fee when no term names it and the contract \
says no unlisted charge may be added. A fee that no term in force either allows or excludes is \
not a finding: it stops a conclusion.
- Discount: if the goods owed reach the threshold, the discount due is that percentage of the \
goods owed; a finding is the discount due less the discount given.
- Header: a subtotal above the sum of the lines, tax above rate x subtotal, or a total above \
subtotal plus tax is an arithmetic error.
- Duplicate: the same supplier invoice number and total as an earlier invoice; or the same order, \
lines and total as an earlier invoice when the deliveries do not cover both. The whole pre-tax \
amount is then overbilled and you report no other finding.
- Line amounts round half up to cents. Differences of 0.01 or less are not findings. Charging less \
than allowed is never a finding and never offsets another overcharge.

Error types
- wrong_unit_price: a price above the contract price that is neither of the two below.
- expired_rate: the billed price is a price from a lapsed or superseded clause. This name wins \
over the next.
- missed_volume_tier: the billed price is that of a lower tier than the quantity reaches.
- quantity_above_delivery: more units billed than accepted.
- over_cap: above the per-invoice cap for the item.
- missed_discount: a discount the contract grants is missing or too small.
- unauthorised_fee: a fee not allowed, or above its limit.
- arithmetic_error: a line or header figure that does not add up.
- duplicate_invoice: already billed.

The answer
- decision: "dispute" if there is any finding; otherwise "insufficient_evidence" if something \
stops a conclusion (unknown supplier, no purchase order found, no delivery record, no price term \
in force for an item, a fee no term allows or excludes, a vague term that blocks, or conflicting \
terms); otherwise "approve".
- findings: one per problem, with line_no of the invoice line (lines are numbered from 1 in the \
order printed), or null for a missed discount, a duplicate or a header arithmetic error. \
overbilled is that finding's amount as a plain number such as "125.50". For price, tier, expired \
rate, cap, discount and fee findings give clause_id of the clause in force that sets the limit and \
quote, the exact contiguous words of it that state the term, copied character for character. For \
arithmetic, quantity and duplicate findings both are null.
- total_overbilled: what the invoice asks before tax less what is owed, taking into account that a \
percentage discount shrinks along with an overcharge; "0" when nothing is owed back."""

# Registered here so that rendering, caching and tracing treat it like any other task.
prompts.SYSTEM[TASK] = (VERSION, PROMPT)


class FindingAnswer(Strict):
    error_type: ErrorType
    line_no: int | None
    overbilled: str
    clause_id: str | None
    quote: str | None


class CheckAnswer(Strict):
    decision: Decision
    findings: list[FindingAnswer]
    total_overbilled: str


def _cites(text: str, order_id: str) -> bool:
    """Whether the order number is printed, however it is written."""
    number = re.sub(r"^PO\W*", "", order_id, flags=re.IGNORECASE)
    return re.search(rf"(?<![\d.,]){re.escape(number)}(?![\d]|[.,]\d)", text) is not None


def _supplier(dataset: Dataset, parsed: ParsedInvoice) -> str | None:
    """Who sent the invoice: by the name the parser read, else by what is printed anywhere."""
    if parsed.invoice and (
        found := match_supplier(parsed.invoice.supplier_name, dataset.suppliers)
    ):
        return found
    printed = normalise_name(parsed.text)
    named = (k for k, name in dataset.suppliers.items() if normalise_name(name) in printed)
    cited = (o.supplier_id for o in dataset.orders if _cites(parsed.text, o.id))
    return next(named, None) or next(cited, None)


def build_payload(dataset: Dataset, parsed: ParsedInvoice) -> dict[str, Any]:
    text = parsed.text
    supplier = _supplier(dataset, parsed)
    orders = [o for o in dataset.orders if o.supplier_id == supplier]
    order_ids = {o.id for o in orders}

    def dump(items: list[Any]) -> list[dict[str, Any]]:
        return [item.model_dump(mode="json") for item in items]

    return {
        "invoice_text": text,
        "supplier": dataset.suppliers.get(supplier or ""),
        "contract_clauses": dump(dataset.supplier_clauses(supplier)),
        "purchase_orders": dump(orders),
        "deliveries": dump([d for d in dataset.deliveries if d.purchase_order_id in order_ids]),
        "earlier_invoices": dump([p for p in dataset.past_invoices if p.supplier_id == supplier]),
    }
