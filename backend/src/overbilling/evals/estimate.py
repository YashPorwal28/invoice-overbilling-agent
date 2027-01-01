"""What a paid run would cost, worked out without calling a paid API.

The prompts are the real ones. For the agent the pipeline runs with the scripted provider and
each request it would have sent is measured.
"""

import hashlib
import json
import math
import os
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import yaml
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from overbilling import db, retrieval
from overbilling.evals import DEFAULT_CAP_USD, single_prompt
from overbilling.evals.dataset import Dataset
from overbilling.evals.variants import require_seeded
from overbilling.invoice_pdf import read_invoice
from overbilling.llm import T, Tier, Usage, prompts
from overbilling.llm.meter import PRICES, Price, load_prices
from overbilling.llm.scripted import ScriptedProvider
from overbilling.pipeline import service
from overbilling.settings import Settings

CHARS_PER_TOKEN = 4
# hidden reasoning, billed as output, assumed for each call
REASONING_TOKENS: dict[Tier, int] = {"cheap": 500, "strong": 2000}
SINGLE_PROMPT_ANSWER_TOKENS = 500
# allowance on the total for retries, rejected answers and escalations
MARGIN = Decimal("1.5")


def tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


@dataclass(frozen=True)
class Call:
    tier: Tier
    input_tokens: int
    answer_tokens: int
    # identical structured requests are answered once when the cache is on
    key: str | None = None


@dataclass
class Recorder(ScriptedProvider):
    """The scripted provider, noting the size of everything asked and answered."""

    calls: list[Call] = field(default_factory=list)

    def structured(
        self, task: str, tier: Tier, payload: dict[str, Any], schema: type[T]
    ) -> tuple[T, Usage]:
        answer, usage = super().structured(task, tier, payload, schema)
        sent = _request(task, payload, schema)
        key = hashlib.sha256(f"{tier}{sent}".encode()).hexdigest()
        self.calls.append(Call(tier, tokens(len(sent)), tokens(len(answer.model_dump_json())), key))
        return answer, usage

    def next_action(
        self, messages: Sequence[BaseMessage], tools: Sequence[Any]
    ) -> tuple[AIMessage, Usage]:
        reply, usage = super().next_action(messages, tools)
        sent = json.dumps([convert_to_openai_tool(tool) for tool in tools])
        for message in messages:
            sent += str(message.content)
            if isinstance(message, AIMessage):
                sent += json.dumps(message.tool_calls)
        answer = json.dumps(reply.tool_calls)
        self.calls.append(Call("strong", tokens(len(sent)), tokens(len(answer))))
        return reply, usage


def _request(task: str, payload: dict[str, Any], schema: type[T]) -> str:
    system, user = prompts.render(task, payload)
    return system + user + json.dumps(schema.model_json_schema())


@contextmanager
def _offline() -> Iterator[None]:
    """No key, so that nothing here can reach a paid API."""
    before = os.environ.get("OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = ""
    try:
        yield
    finally:
        if before is None:
            del os.environ["OPENAI_API_KEY"]
        else:
            os.environ["OPENAI_API_KEY"] = before


@contextmanager
def _recording(recorder: Recorder, embedded: list[int]) -> Iterator[None]:
    # vars() rather than assignment: these are names the modules imported for their own use
    patched_service, patched_retrieval = vars(service), vars(retrieval)
    make_llm, embed = patched_service["make_llm"], patched_retrieval["embed"]

    def measured(texts: list[str]) -> list[list[float]]:
        embedded.extend(tokens(len(text)) for text in texts)
        return [*embed(texts)]

    patched_service["make_llm"] = lambda settings: recorder
    patched_retrieval["embed"] = measured
    try:
        yield
    finally:
        patched_service["make_llm"], patched_retrieval["embed"] = make_llm, embed


def _agent_calls(
    dataset: Dataset, split: str, limit: int | None
) -> tuple[list[Call], list[int], int]:
    recorder, failed = Recorder(), 0
    embedded: list[int] = []
    invoices = dataset.invoices(split)[:limit]
    pool = db.open_pool(Settings().database_url)
    try:
        require_seeded(pool, invoices)
        with _recording(recorder, embedded):
            for _, pdf in invoices:
                try:
                    service.check_invoice(pool, pdf, use_cache=False)
                except Exception:
                    failed += 1
    finally:
        pool.close()
    return recorder.calls, embedded, failed


def _single_prompt_calls(dataset: Dataset, split: str, limit: int | None) -> list[Call]:
    calls = []
    for _, pdf in dataset.invoices(split)[:limit]:
        payload = single_prompt.build_payload(dataset, read_invoice(pdf))
        sent = _request(single_prompt.TASK, payload, single_prompt.CheckAnswer)
        calls.append(Call("strong", tokens(len(sent)), SINGLE_PROMPT_ANSWER_TOKENS))
    return calls


def estimate(variant: str, split: str, *, limit: int | None, use_cache: bool) -> str:
    settings = Settings()
    dataset = Dataset(settings.data_dir)
    n = len(dataset.invoices(split)[:limit])
    head = f"Estimate for {variant} on {split}, {n} invoices. No paid calls were made."
    if variant == "baseline":
        return f"{head}\nThe baseline calls no model: USD 0."

    names: dict[Tier, str] = {
        "cheap": settings.llm_cheap_model,
        "strong": settings.llm_strong_model,
    }
    prices: dict[str, Price] = load_prices([*names.values(), settings.embedding_model])
    embedded: list[int] = []
    failed = 0
    with _offline():
        if variant == "agent":
            calls, embedded, failed = _agent_calls(dataset, split, limit)
        else:
            calls = _single_prompt_calls(dataset, split, limit)
    if use_cache:
        unique = {call.key or str(i): call for i, call in enumerate(calls)}
        calls = list(unique.values())

    totals: defaultdict[Tier, list[int]] = defaultdict(lambda: [0, 0, 0])
    for call in calls:
        row = totals[call.tier]
        row[0] += 1
        row[1] += call.input_tokens
        row[2] += call.answer_tokens

    lines = [head]
    total = Decimal(0)
    for tier, (count, sent, answered) in sorted(totals.items()):
        model = names[tier]
        reasoning = count * REASONING_TOKENS[tier]
        price = prices[model]
        cost = price.cost(Usage(sent, answered + reasoning))
        total += cost
        lines.append(
            f"  {model}: {count} calls, {sent} tokens in x {price.input}/M + "
            f"({answered} answer + {reasoning} reasoning) tokens out x {price.output}/M "
            f"= USD {cost:.4f}"
        )
    if embedded:
        price = prices[settings.embedding_model]
        cost = price.cost(Usage(sum(embedded)))
        total += cost
        lines.append(
            f"  {settings.embedding_model}: {len(embedded)} queries, {sum(embedded)} tokens in "
            f"x {price.input}/M = USD {cost:.4f}"
        )
    lines.append(f"  Total: USD {total:.4f} (USD {total / max(n, 1):.4f} per invoice)")
    lines.append(f"  With a margin of {MARGIN}x: USD {total * MARGIN:.4f}")
    if total * MARGIN > DEFAULT_CAP_USD:
        command = f"uv run overbilling eval --variant {variant} --split {split}"
        if limit is not None:
            command += f" --limit {limit}"
        if not use_cache:
            command += " --no-cache"
        lines.append(
            f"That is above the default cap of USD {DEFAULT_CAP_USD}, so the run would stop "
            f"early. To cover it:\n  {command} --max-cost-usd {math.ceil(total * MARGIN)}"
        )
    lines.append("Assumptions:")
    lines.append(
        "  - no retries of failed requests and no answers rejected by a check or the schema; "
        "the margin is there for them"
    )
    lines.append(f"  - {CHARS_PER_TOKEN} characters per token; JSON schemas count as input")
    allowances = ", ".join(f"{REASONING_TOKENS[tier]} on {names[tier]}" for tier in sorted(totals))
    lines.append(f"  - hidden reasoning tokens per call: {allowances}")
    priced_on = yaml.safe_load(PRICES.read_text())["as_of"]
    lines.append(
        f"  - no discount for cached input; prices as of {priced_on}, from config/prices.yaml"
    )
    if variant == "agent":
        lines.append(
            "  - calls and answer sizes are those of the scripted provider; a real model may "
            "escalate to the strong model, investigate for more steps or write longer answers"
        )
        lines.append(
            "  - "
            + (
                "identical requests are paid for once (empty cache)"
                if use_cache
                else "no cache: every request is paid for"
            )
        )
        lines.append("  - clause embeddings made when seeding are not included")
    else:
        lines.append(f"  - {SINGLE_PROMPT_ANSWER_TOKENS} tokens of visible answer per invoice")
    if failed:
        lines.append(f"  - {failed} invoices failed and are only partly counted")
    return "\n".join(lines)
