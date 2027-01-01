"""Every model call of a run goes through here: prices, budget, cache and trace."""

import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
import openai
import yaml
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from overbilling.llm import (
    LLM,
    MAX_OUTPUT_TOKENS,
    MAX_RETRIES,
    SchemaFailure,
    T,
    Tier,
    Usage,
    prompts,
)
from overbilling.settings import ROOT

PRICES = ROOT / "config" / "prices.yaml"
BUDGET_USD = Decimal("0.50")
BUDGET_TOKENS = 400_000
MILLION = Decimal(1_000_000)
# fewer characters per token than text really has, so that a reservation errs high
CHARS_PER_TOKEN = 2


class BudgetExceeded(Exception):
    pass


class UnknownModel(ValueError):
    pass


@dataclass(frozen=True)
class Price:
    input: Decimal
    cached_input: Decimal
    output: Decimal

    def cost(self, usage: Usage) -> Decimal:
        fresh = usage.input_tokens - usage.cached_input_tokens
        total = (
            fresh * self.input
            + usage.cached_input_tokens * self.cached_input
            + usage.output_tokens * self.output
        )
        return (total / MILLION).quantize(Decimal("0.00000001"))


FREE = Price(Decimal(0), Decimal(0), Decimal(0))


def load_prices(models: Sequence[str]) -> dict[str, Price]:
    """Fails before any call if a model has no price, because the cost cap could not see it."""
    table = yaml.safe_load(PRICES.read_text())["models"]
    missing = sorted(set(models) - table.keys())
    if missing:
        raise UnknownModel(f"No price for {', '.join(missing)} in {PRICES}. Add it there.")
    return {
        name: Price(
            Decimal(table[name]["input"]),
            Decimal(table[name].get("cached_input", table[name]["input"])),
            Decimal(table[name].get("output", "0")),
        )
        for name in models
    }


@dataclass
class Step:
    node: str
    latency_ms: int
    status: str = "ok"
    model: str | None = None
    prompt_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    detail: dict[str, Any] = field(default_factory=dict)


def _reached_no_model(error: Exception) -> bool:
    """A rejected request, or one that never left, is not billed."""
    if isinstance(error, openai.APIStatusError):
        return error.status_code < 500
    cause: BaseException | None = error
    # LangChain wraps the client's error, which wraps the transport's
    while cause and not isinstance(cause, httpx.ConnectError | httpx.ConnectTimeout):
        cause = cause.__cause__
    return cause is not None


def elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


class Meter:
    def __init__(
        self,
        llm: LLM,
        embedding_model: str,
        record: Callable[[Step], None],
        *,
        pool: ConnectionPool | None,
        budget_usd: Decimal = BUDGET_USD,
        budget_tokens: int = BUDGET_TOKENS,
        spent_usd: Decimal = Decimal(0),
        spent_tokens: int = 0,
    ) -> None:
        self.llm = llm
        self.embedding_model = embedding_model
        self.record = record
        self.pool = pool if llm.cacheable else None
        self.budget_usd = budget_usd
        self.budget_tokens = budget_tokens
        self.spent_usd = spent_usd
        self.spent_tokens = spent_tokens
        # true once a call was not made for lack of budget
        self.refused = False
        self._reserved_usd = Decimal(0)
        # also signalled when a reservation is given back
        self._lock = threading.Condition()
        if llm.id == "openai":
            self.prices = load_prices([llm.model("cheap"), llm.model("strong"), embedding_model])
        else:
            self.prices = {}

    def _require(self, upcoming_usd: Decimal) -> None:
        used_up = self.spent_usd >= self.budget_usd or self.spent_tokens >= self.budget_tokens
        if used_up or self.spent_usd + self._reserved_usd + upcoming_usd > self.budget_usd:
            self.refused = True
            raise BudgetExceeded(
                f"The run's budget of {self.budget_usd} USD or {self.budget_tokens} tokens is used."
            )

    def check_budget(self, queries: Sequence[str] = ()) -> None:
        """queries are about to be embedded."""
        chars = sum(map(len, queries))
        price = self.prices.get(self.embedding_model, FREE)
        with self._lock:
            self._require(price.cost(Usage(chars // CHARS_PER_TOKEN)))

    @contextmanager
    def _reserved(self, model: str, chars: int, attempts: int) -> Iterator[Usage]:
        """Holds the most a call could cost, so calls made side by side cannot pass the budget.

        A call that does not fit beside those in flight waits for them, since they usually cost
        far less than was held for them. Yields what to charge if the outcome stays unknown.
        """
        price = self.prices.get(model, FREE)
        worst = Usage(attempts * (chars // CHARS_PER_TOKEN + 1), attempts * MAX_OUTPUT_TOKENS)
        most = price.cost(worst)
        with self._lock:
            while self._reserved_usd and (
                self.spent_usd + self._reserved_usd + most > self.budget_usd
            ):
                self._lock.wait()
            self._require(most)
            self._reserved_usd += most
        try:
            yield worst
        finally:
            with self._lock:
                self._reserved_usd -= most
                self._lock.notify_all()

    def _charge(
        self,
        node: str,
        model: str,
        usage: Usage,
        started: float,
        status: str,
        version: str | None,
        detail: dict[str, Any],
    ) -> None:
        cost = self.prices.get(model, FREE).cost(usage)
        with self._lock:
            self.spent_usd += cost
            self.spent_tokens += usage.input_tokens + usage.output_tokens
        self.record(
            Step(
                node=node,
                model=model,
                prompt_version=version,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=cost,
                latency_ms=elapsed_ms(started),
                status=status,
                detail=detail,
            )
        )

    def _failed(
        self,
        node: str,
        model: str,
        started: float,
        version: str,
        detail: dict[str, Any],
        error: Exception,
        worst: Usage,
    ) -> None:
        # only the type: an API error message can carry request details
        detail = {**detail, "error": type(error).__name__}
        usage = Usage() if _reached_no_model(error) else worst
        self._charge(node, model, usage, started, "error", version, detail)

    def embedded(self, node: str, tokens: int, started: float) -> None:
        self._charge(node, self.embedding_model, Usage(tokens), started, "ok", None, {})

    def structured(
        self,
        task: str,
        tier: Tier,
        payload: dict[str, Any],
        schema: type[T],
        *,
        node: str,
        about: dict[str, Any] | None = None,
        retried: bool = False,
        accept: Callable[[T], bool] | None = None,
    ) -> T:
        """accept says whether the answer passed the caller's checks; only those are cached."""
        model = self.llm.model(tier)
        version = prompts.version(task)
        detail = {"task": task, "tier": tier, **(about or {})}
        started = time.monotonic()
        keyed = [model, version, schema.model_json_schema(), payload]
        key = hashlib.sha256(json.dumps(keyed, sort_keys=True).encode()).hexdigest()
        if self.pool:
            with self.pool.connection() as conn:
                row = conn.execute(
                    "SELECT response FROM llm_cache WHERE key = %s", (key,)
                ).fetchone()
            if row:
                self._charge(node, model, Usage(), started, "cached", version, detail)
                return schema.model_validate(row[0])
        sent = "".join(prompts.render(task, payload)) + json.dumps(schema.model_json_schema())
        with self._reserved(model, len(sent), 1 + MAX_RETRIES) as worst:
            try:
                answer, usage = self.llm.structured(task, tier, payload, schema)
            except SchemaFailure as failure:
                # an answer came back, so only its own attempt is unaccounted for
                attempts = 1 + MAX_RETRIES
                once = Usage(worst.input_tokens // attempts, MAX_OUTPUT_TOKENS)
                used = failure.usage or once
                self._charge(node, model, used, started, "error", version, detail)
                raise
            except Exception as error:
                self._failed(node, model, started, version, detail, error, worst)
                raise
            status = "retried" if retried else "ok"
            self._charge(node, model, usage, started, status, version, detail)
        if self.pool and (accept is None or accept(answer)):
            with self.pool.connection() as conn:
                conn.execute(
                    "INSERT INTO llm_cache (key, response) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (key, Jsonb(answer.model_dump(mode="json"))),
                )
        return answer

    def next_action(
        self, messages: Sequence[BaseMessage], tools: Sequence[Any], *, node: str
    ) -> tuple[AIMessage, Usage]:
        started = time.monotonic()
        model, version = self.llm.model("strong"), prompts.version("investigate")
        sent = json.dumps([convert_to_openai_tool(tool) for tool in tools])
        for message in messages:
            sent += str(message.content)
            if isinstance(message, AIMessage):
                sent += json.dumps(message.tool_calls)
        with self._reserved(model, len(sent), 1) as worst:
            try:
                reply, usage = self.llm.next_action(messages, tools)
            except Exception as error:
                self._failed(node, model, started, version, {}, error, worst)
                raise
            detail = {"tools": [call["name"] for call in reply.tool_calls]}
            self._charge(node, model, usage, started, "ok", version, detail)
        return reply, usage
