"""The scripted demo provider: deterministic stand-ins for each model task, with no network.

It reads clauses with the regular-expression reader and follows a fixed investigation script.
It sees only what a model would see.
"""

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from overbilling.clause_patterns import read_clause
from overbilling.llm import T, Tier, Usage
from overbilling.llm.wire import ClauseWire, InvoiceWire, LetterWire, from_rule
from overbilling.models import Clause

OPENING = (
    "We have checked your invoice against our contract, purchase order and delivery records and "
    "cannot accept it as billed. The points we dispute are set out below."
)
CLOSING = (
    "Please send a corrected invoice or a credit note, or tell us which record you believe we "
    "have read wrongly. We are holding this invoice until then."
)


class ScriptedProvider:
    id = "scripted"
    label = "scripted demo provider"
    cacheable = False

    def model(self, tier: Tier) -> str:
        return "scripted"

    def structured(
        self, task: str, tier: Tier, payload: dict[str, Any], schema: type[T]
    ) -> tuple[T, Usage]:
        match task:
            case "interpret_clause":
                answer: Any = _read_clause(payload)
            case "write_letter":
                answer = LetterWire(opening=OPENING, closing=CLOSING)
            case "read_invoice":
                # The code parser is all there is offline, so there is no second reading.
                answer = InvoiceWire.model_validate(
                    {name: None for name in InvoiceWire.model_fields} | {"lines": []}
                )
            case _:
                raise ValueError(f"no scripted answer for {task}")
        return schema.model_validate(answer.model_dump()), Usage()

    def next_action(
        self, messages: Sequence[BaseMessage], tools: Sequence[Any]
    ) -> tuple[AIMessage, Usage]:
        name, args = _investigate(messages)
        call = {"name": name, "args": args, "id": f"scripted-{len(messages)}"}
        return AIMessage(content="", tool_calls=[call]), Usage()


def _read_clause(payload: dict[str, Any]) -> ClauseWire:
    # only the text and the contract's own codes matter to the reader
    clause = Clause(
        id=f"{payload['document_id']}#0",
        document_id=payload["document_id"],
        contract_id=payload["contract_id"],
        supplier_id="",
        document_kind="base",
        section="0",
        heading=payload["heading"],
        text=payload["text"],
        effective_from="2000-01-01",
    )
    return ClauseWire(rules=[from_rule(rule) for rule in read_clause(clause).rules])


def _case(messages: Sequence[BaseMessage]) -> dict[str, Any]:
    text = str(messages[1].content)
    case: dict[str, Any] = json.loads(text[text.index("{") : text.rindex("}") + 1])
    return case


def _results(messages: Sequence[BaseMessage]) -> list[tuple[str, dict[str, Any], Any]]:
    """Each earlier call with its parsed result, None where the tool refused."""
    answers = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    results = []
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                answer = answers[str(call["id"])]
                parsed = None if answer.status == "error" else json.loads(str(answer.content))
                results.append((call["name"], call["args"], parsed))
    return results


def _finish(summary: str, order: str | None = None) -> tuple[str, dict[str, Any]]:
    return "finish", {
        "summary": summary,
        "proposed_purchase_order_id": order,
        "extra_clause_ids": [],
    }


def _investigate(messages: Sequence[BaseMessage]) -> tuple[str, dict[str, Any]]:
    case = _case(messages)
    done = _results(messages)
    goods = {line["sku"]: line["quantity"] for line in case["lines"] if line["sku"]}
    reference = case["matched_order"] or case["po_reference"]

    def result_of(tool: str, **arguments: Any) -> list[Any]:
        return [result for name, args, result in done if name == tool and args == arguments]

    if reference:
        cited = result_of("get_purchase_order", id=reference)
        if not cited:
            return "get_purchase_order", {"id": reference}
        order = cited[0]
        if order and goods.keys() <= {line["sku"] for line in order["lines"]}:
            if not result_of("get_deliveries", purchase_order_id=order["id"]):
                return "get_deliveries", {"purchase_order_id": order["id"]}
            return _finish(f"Checked order {order['id']} and its deliveries. They fit the invoice.")
    if not goods:
        return _finish("There are no goods lines to search the orders with.")

    sku, quantity = next(iter(goods.items()))
    found = result_of("find_purchase_orders", sku=sku, quantity=quantity)
    if not found:
        return "find_purchase_orders", {"sku": sku, "quantity": quantity}
    if not (found[0] and found[0]["purchase_orders"]):
        found = result_of("find_purchase_orders", sku=sku)
        if not found:
            return "find_purchase_orders", {"sku": sku}

    def exact(order: dict[str, Any]) -> int:
        ordered = {line["sku"]: line["quantity"] for line in order["lines"]}
        return sum(ordered[sku] == quantity for sku, quantity in goods.items())

    orders = found[0]["purchase_orders"] if found[0] else []
    fitting = [o for o in orders if goods.keys() <= {line["sku"] for line in o["lines"]}]
    best = max((exact(o) for o in fitting), default=0)
    winners = [o["id"] for o in fitting if exact(o) == best]
    if len(winners) != 1:
        return _finish("No single purchase order fits the billed items better than the others.")
    if not result_of("get_deliveries", purchase_order_id=winners[0]):
        return "get_deliveries", {"purchase_order_id": winners[0]}
    return _finish(f"Order {winners[0]} matches the billed items and quantities.", winners[0])
