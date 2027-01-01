"""A bounded look into the problems found, through the read-only MCP tools.

The model chooses which records to read. Code sets the supplier, limits the calls, and checks
anything the model proposes before using it.
"""

import asyncio
import contextvars
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from overbilling import records
from overbilling.llm import Usage, prompts, request_timeout
from overbilling.llm.meter import BudgetExceeded
from overbilling.llm.wire import FinishWire
from overbilling.matching import (
    best_order,
    billed_quantities,
    carries,
    order_fits,
    rebilled,
)
from overbilling.mcp_server import RESULT_LIMIT
from overbilling.models import Assessment, ErrorType, Invoice, LineKind
from overbilling.pipeline.nodes import Context, State

log = logging.getLogger(__name__)

TOOLS = {
    "find_purchase_orders",
    "get_purchase_order",
    "get_deliveries",
    "search_invoice_history",
    "search_contract",
}
MAX_CALLS = 6
MAX_TOKENS = 30_000
TIMEOUT_SECONDS = 90
EXCERPT = 500
SUMMARY_LIMIT = 600
MAX_EXTRA_CLAUSES = 10

FINISH = {
    "type": "function",
    "function": {
        "name": "finish",
        "description": "End the investigation and report.",
        "parameters": FinishWire.model_json_schema(),
    },
}


def _server_environment(context: Context, supplier: str) -> dict[str, str]:
    url = context.settings.database_ro_url
    return {
        "PATH": os.environ.get("PATH", ""),
        "DATABASE_URL": url,
        "DATABASE_RO_URL": url,
        # set empty, or the server would read the key from .env
        "OPENAI_API_KEY": "",
        "MCP_SUPPLIER_ID": supplier,
    }


def _brief(state: State) -> str:
    invoice = Invoice.model_validate(state["invoice"])
    assessment = Assessment.model_validate(state["assessment"])
    return prompts.block(
        "case_data",
        json.dumps(
            {
                "invoice_number": invoice.invoice_number,
                "invoice_date": str(invoice.invoice_date),
                "po_reference": invoice.po_reference,
                "matched_order": state.get("order_id"),
                "lines": [
                    {
                        "sku": line.sku,
                        "description": line.description,
                        "quantity": str(line.quantity),
                        "unit_price": str(line.unit_price),
                    }
                    for line in invoice.lines
                    if line.kind is LineKind.GOODS
                ],
                "findings": [
                    {"type": f.error_type.value, "line_no": f.line_no, "about": f.explanation}
                    for f in assessment.findings
                ],
                "open_questions": [
                    {"code": q.code, "about": q.detail} for q in assessment.open_questions
                ],
            }
        ),
    )


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


async def _converse(
    context: Context,
    supplier: str,
    brief: str,
    steps: list[dict[str, Any]],
) -> tuple[FinishWire | None, str]:
    """Runs the tool loop, adding each call to steps. Returns the report and why it stopped."""
    client = MultiServerMCPClient(
        {
            "records": {
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", "overbilling.mcp_server"],
                "env": _server_environment(context, supplier),
            }
        }
    )
    deadline = asyncio.get_running_loop().time() + TIMEOUT_SECONDS
    async with client.session("records") as session:
        # inside the session, or leaving it on a timeout would surface as a transport error
        try:
            async with asyncio.timeout_at(deadline):
                tools = await load_mcp_tools(session)
                return await _tool_loop(context, tools, brief, steps, deadline)
        except TimeoutError:
            return None, "timeout"


async def _ask(
    context: Context, messages: list[BaseMessage], offered: list[Any], deadline: float
) -> tuple[AIMessage, Usage]:
    loop = asyncio.get_running_loop()
    remaining = deadline - loop.time()

    def call() -> tuple[AIMessage, Usage]:
        request_timeout.set(remaining)
        return context.meter.next_action(messages, offered, node="investigate")

    # Its own thread, left behind at the deadline: closing the loop waits for the default ones.
    thread = ThreadPoolExecutor(1)
    try:
        return await loop.run_in_executor(thread, contextvars.copy_context().run, call)
    finally:
        thread.shutdown(wait=False)


async def _tool_loop(
    context: Context,
    listed: list[BaseTool],
    brief: str,
    steps: list[dict[str, Any]],
    deadline: float,
) -> tuple[FinishWire | None, str]:
    tools = {tool.name: tool for tool in listed if tool.name in TOOLS}
    offered = [*tools.values(), FINISH]
    messages: list[BaseMessage] = [
        SystemMessage(prompts.system("investigate")),
        HumanMessage(brief),
    ]
    seen: set[str] = set()
    tokens = 0
    # one turn beyond the last call, for the report
    for _ in range(MAX_CALLS + 1):
        if tokens >= MAX_TOKENS:
            return None, "token_budget"
        try:
            reply, usage = await _ask(context, messages, offered, deadline)
        except BudgetExceeded:
            # caught here because leaving the session would wrap it in an exception group
            return None, "budget"
        tokens += usage.input_tokens + usage.output_tokens
        if not reply.tool_calls:
            return None, "no_action"
        call = reply.tool_calls[0]
        name, args = call["name"], call["args"]
        if name == "finish":
            try:
                return FinishWire.model_validate(args), "finished"
            except ValueError:
                return None, "bad_report"
        if len(steps) == MAX_CALLS:
            return None, "step_limit"
        key = json.dumps([name, args], sort_keys=True)
        status = "error"
        if name not in tools:
            result = f"There is no tool called {name}."
        elif key in seen:
            result = "This call was already made. Use its result or finish."
        else:
            seen.add(key)
            # invoked as a tool call, the answer says whether the server refused it
            answer = await tools[name].ainvoke({**call, "type": "tool_call"})
            result, status = _text(answer.content), answer.status
        steps.append({"tool": name[:60], "arguments": args, "result_excerpt": result[:EXCERPT]})
        # every call in the reply needs an answer, though only the first is run
        messages.append(reply)
        messages.append(ToolMessage(result[:RESULT_LIMIT], tool_call_id=call["id"], status=status))
        messages += [
            ToolMessage("Call one tool at a time.", tool_call_id=c["id"], status="error")
            for c in reply.tool_calls[1:]
        ]
    return None, "step_limit"


def order_refusal(context: Context, state: State, proposed: str) -> str | None:
    """Why the proposed purchase order may not replace the cited one, or None if it may."""
    invoice = Invoice.model_validate(state["invoice"])
    assessment = Assessment.model_validate(state["assessment"])
    supplier = state.get("supplier_id")
    assert supplier
    billed = billed_quantities(invoice)
    if not billed:
        return "the invoice bills no coded items"
    if any(f.error_type is ErrorType.DUPLICATE_INVOICE for f in assessment.findings):
        return "the invoice repeats one already billed"

    with context.pool.connection() as conn:
        orders = records.find_purchase_orders(conn, supplier_id=supplier, limit=10_000)
        cited = next((o for o in orders if o.id == state.get("order_id")), None)
        if cited and carries(cited, billed):
            return f"the cited order {cited.id} exists and covers every billed item"
        deliveries = [
            delivery
            for order in orders
            for delivery in records.get_deliveries(conn, order.id, supplier_id=supplier)
        ]
        past = records.past_invoices(conn, supplier_id=supplier)

    if rebilled(invoice, past):
        return "the same goods and total have been billed before"
    fits = order_fits(invoice, orders, deliveries, past)
    if proposed not in fits:
        return "it is not an order of this supplier that delivered every billed item in time"
    if best_order(fits) != proposed:
        return "no single order fits the invoice better than every other"
    return None


def investigate(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    supplier = state.get("supplier_id")
    assert supplier
    steps: list[dict[str, Any]] = []
    report: FinishWire | None = None
    try:
        # the outer limit is for a server that never starts
        report, reason = asyncio.run(
            asyncio.wait_for(
                _converse(context, supplier, _brief(state), steps), timeout=TIMEOUT_SECONDS + 30
            )
        )
    except TimeoutError:
        reason = "timeout"
    except Exception:
        # the findings stand without it, so a failed investigation does not fail the run
        log.warning("investigation failed", exc_info=True)
        reason = "error"

    summary = ""
    notes: list[str] = []
    accepted = None
    extra: list[str] = []
    if report:
        summary = report.summary[:SUMMARY_LIMIT]
        proposed = report.proposed_purchase_order_id
        if proposed and proposed != state.get("order_id"):
            refusal = order_refusal(context, state, proposed)
            if refusal:
                notes.append(f"Code check: order {proposed[:40]} was not used, because {refusal}.")
            else:
                accepted = proposed
                invoice = Invoice.model_validate(state["invoice"])
                notes.append(
                    f"Code check: the invoice was recalculated against order {proposed} "
                    f"instead of the cited {invoice.po_reference!r}."
                )
        with context.pool.connection() as conn:
            wanted = report.extra_clause_ids[:MAX_EXTRA_CLAUSES]
            known = records.get_clauses(conn, wanted, supplier_id=supplier)
        extra = [c.id for c in known if c.id not in state.get("clause_ids", [])]

    investigation = {
        "summary": summary or f"The investigation stopped early ({reason}).",
        "code_notes": notes,
        "steps": steps,
        "proposed_po": accepted,
        "stop_reason": reason,
    }
    update: dict[str, Any] = {
        "investigation": investigation,
        "corrected_order_id": accepted,
        "extra_clause_ids": extra,
        "before_investigation": {
            "assessment": state["assessment"],
            "rules": state.get("rules", []),
        },
    }
    return update, {
        "stop_reason": reason,
        "calls": [s["tool"] for s in steps],
        "proposed_po": accepted,
        "extra_clause_ids": extra,
    }
