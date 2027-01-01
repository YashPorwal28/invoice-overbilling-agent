import contextlib
import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import openai
import pytest
from psycopg_pool import ConnectionPool
from pydantic import SecretStr

from overbilling.llm import SchemaFailure, Usage, request_timeout
from overbilling.llm.meter import BudgetExceeded, Meter, Price, Step, UnknownModel, load_prices
from overbilling.llm.openai_provider import OpenAIProvider
from overbilling.llm.scripted import ScriptedProvider
from overbilling.llm.wire import ClauseWire, FinishWire, InvoiceWire, LetterWire, RuleWire, to_rule
from overbilling.models import Clause
from overbilling.pipeline import investigate
from overbilling.pipeline.nodes import read_rules, rule_problem
from overbilling.settings import Settings

CLAUSE = Clause(
    id="CON-9#2.1",
    document_id="CON-9",
    contract_id="CON-9",
    supplier_id="SUP-9",
    document_kind="base",
    section="2.1",
    heading="Widgets",
    text="Widget WD-100 is supplied at USD 1,250.00 per unit.",
    effective_from=date(2026, 1, 1),
)


def rule_wire(**fields: Any) -> RuleWire:
    given = dict.fromkeys(RuleWire.model_fields) | fields
    return RuleWire.model_validate(given)


PRICE = rule_wire(
    kind="fixed_price", quote=CLAUSE.text, sku="WD-100", unit_price="1250", tiers=None
)


def completion(content: str) -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-6-luna",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "prompt_tokens_details": {"cached_tokens": 400},
        },
    }


TOOL_RESPONSE = {
    "id": "resp_1",
    "object": "response",
    "created_at": 0,
    "model": "gpt-6.2-sol",
    "status": "completed",
    "parallel_tool_calls": False,
    "tool_choice": "required",
    "tools": [],
    "output": [
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_1",
            "name": "finish",
            "status": "completed",
            "arguments": json.dumps(
                {"summary": "Done.", "proposed_purchase_order_id": None, "extra_clause_ids": []}
            ),
        }
    ],
    "usage": {
        "input_tokens": 50,
        "output_tokens": 10,
        "total_tokens": 60,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    },
}


def openai_with(answers: list[str], sent: list[dict[str, Any]], **models: str) -> OpenAIProvider:
    replies = iter(answers)

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json=TOOL_RESPONSE)
        return httpx.Response(200, json=completion(next(replies)))

    settings = Settings(openai_api_key=SecretStr("test-key"), **models)
    return OpenAIProvider(settings, httpx.Client(transport=httpx.MockTransport(handle)))


def assert_strict(node: Any) -> None:
    if isinstance(node, dict):
        assert not {"oneOf", "default", "discriminator", "pattern"} & node.keys(), node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert sorted(node["required"]) == sorted(node["properties"])
        for value in node.values():
            assert_strict(value)
    elif isinstance(node, list):
        for value in node:
            assert_strict(value)


@pytest.mark.parametrize("schema", [ClauseWire, InvoiceWire, LetterWire, FinishWire])
def test_what_is_sent_meets_openais_strict_rules(schema: Any) -> None:
    sent: list[dict[str, Any]] = []
    empty = {
        ClauseWire: {"rules": []},
        InvoiceWire: dict.fromkeys(InvoiceWire.model_fields) | {"lines": []},
        LetterWire: {"opening": "a", "closing": "b"},
        FinishWire: {"summary": "a", "proposed_purchase_order_id": None, "extra_clause_ids": []},
    }[schema]
    provider = openai_with([json.dumps(empty)], sent)
    payload = {"heading": "h", "text": "t"}

    answer, usage = provider.structured("interpret_clause", "cheap", payload, schema)

    [request] = sent
    assert answer == schema.model_validate(empty)
    assert usage == Usage(1000, 200, 400)
    assert request["response_format"]["type"] == "json_schema"
    assert request["response_format"]["json_schema"]["strict"] is True
    assert_strict(request["response_format"]["json_schema"]["schema"])
    assert "temperature" not in request
    assert request["max_completion_tokens"] == 8000
    assert "<clause_text>\nt\n</clause_text>" in request["messages"][1]["content"]


def test_the_tool_loop_asks_for_one_tool_call_and_reads_it_back() -> None:
    sent: list[dict[str, Any]] = []
    reply, usage = openai_with([], sent).next_action([], [investigate.FINISH])

    assert [call["name"] for call in reply.tool_calls] == ["finish"]
    assert usage == Usage(50, 10, 0)
    assert sent[0]["tool_choice"] == "required"
    assert sent[0]["parallel_tool_calls"] is False


def test_an_answer_outside_the_schema_is_a_failure_that_still_costs() -> None:
    provider = openai_with(['{"rules": [{"kind": "rebate"}]}'], [])
    with pytest.raises(SchemaFailure) as failure:
        provider.structured("interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire)
    assert failure.value.usage.input_tokens == 1000


def meter(provider: Any, pool: ConnectionPool | None, steps: list[Step], **budget: Any) -> Meter:
    return Meter(provider, "text-embedding-3-small", steps.append, pool=pool, **budget)


@pytest.fixture
def pool(database_url: str) -> Iterator[ConnectionPool]:
    with ConnectionPool(database_url) as opened:
        with opened.connection() as conn:
            conn.execute("DELETE FROM llm_cache")
        yield opened


def test_cost_comes_from_the_price_file_and_cached_answers_are_free(pool: ConnectionPool) -> None:
    answer = json.dumps({"rules": [PRICE.model_dump()]})
    sent: list[dict[str, Any]] = []
    provider = openai_with([answer], sent)
    steps: list[Step] = []
    payload = {"heading": "Widgets", "text": CLAUSE.text}

    for _ in range(2):
        meter(provider, pool, steps).structured(
            "interpret_clause", "cheap", payload, ClauseWire, node="interpret"
        )

    # 600 fresh x 0.10 + 400 cached x 0.01 + 200 out x 0.50, per million
    assert [(s.status, s.cost_usd) for s in steps] == [
        ("ok", Decimal("0.00016400")),
        ("cached", Decimal("0E-8")),
    ]
    assert len(sent) == 1


def test_failures_are_not_cached(pool: ConnectionPool) -> None:
    provider = openai_with(["not json", '{"rules": []}'], [])
    steps: list[Step] = []
    payload = {"heading": "h", "text": "t"}
    with pytest.raises(Exception, match=r"."):
        meter(provider, pool, steps).structured(
            "interpret_clause", "cheap", payload, ClauseWire, node="interpret"
        )

    assert meter(provider, pool, steps).structured(
        "interpret_clause", "cheap", payload, ClauseWire, node="interpret"
    ) == ClauseWire(rules=[])


def test_a_cut_off_answer_is_a_schema_failure_that_is_billed() -> None:
    cut = completion('{"rules": [')
    cut["choices"][0]["finish_reason"] = "length"
    settings = Settings(openai_api_key=SecretStr("test-key"))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=cut))
    provider = OpenAIProvider(settings, httpx.Client(transport=transport))
    steps: list[Step] = []

    with pytest.raises(SchemaFailure):
        meter(provider, None, steps).structured(
            "interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire, node="x"
        )

    assert [(s.status, s.input_tokens, s.output_tokens) for s in steps] == [("error", 1000, 200)]
    assert steps[0].cost_usd > 0


def test_a_failed_api_call_leaves_a_trace_step() -> None:
    settings = Settings(openai_api_key=SecretStr("test-key"))
    transport = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {}}))
    provider = OpenAIProvider(settings, httpx.Client(transport=transport))
    steps: list[Step] = []

    with pytest.raises(openai.BadRequestError):
        meter(provider, None, steps).structured(
            "interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire, node="x"
        )

    assert [s.status for s in steps] == ["error"]
    assert "Request" in steps[0].detail["error"]


def test_an_answer_that_fails_the_callers_check_is_not_cached(pool: ConnectionPool) -> None:
    sent: list[dict[str, Any]] = []
    provider = openai_with(['{"rules": []}'] * 2, sent)
    for _ in range(2):
        meter(provider, pool, []).structured(
            "interpret_clause",
            "cheap",
            {"heading": "h", "text": "t"},
            ClauseWire,
            node="x",
            accept=lambda answer: False,
        )
    assert len(sent) == 2


def test_the_investigators_request_carries_the_time_that_is_left() -> None:
    limits: list[float] = []

    def handle(request: httpx.Request) -> httpx.Response:
        limits.append(request.extensions["timeout"]["read"])
        assert "timeout" not in json.loads(request.content)
        return httpx.Response(500, json={"error": {}})

    settings = Settings(openai_api_key=SecretStr("test-key"))
    provider = OpenAIProvider(settings, httpx.Client(transport=httpx.MockTransport(handle)))
    token = request_timeout.set(7.0)
    try:
        with pytest.raises(openai.InternalServerError):
            provider.next_action([], [investigate.FINISH])
    finally:
        request_timeout.reset(token)
    # one attempt, no retries
    assert limits == [7.0]


def test_a_model_without_a_price_is_refused_before_any_call() -> None:
    sent: list[dict[str, Any]] = []
    provider = openai_with([], sent, llm_strong_model="gpt-unpriced")
    with pytest.raises(UnknownModel, match="gpt-unpriced"):
        meter(provider, None, [])
    assert sent == []
    assert load_prices(["gpt-6.2-sol"])["gpt-6.2-sol"] == Price(
        Decimal("2.00"), Decimal("0.10"), Decimal("10.00")
    )


def test_the_budget_is_checked_before_a_call() -> None:
    sent: list[dict[str, Any]] = []
    spent = meter(openai_with([], sent), None, [], spent_usd=Decimal("0.50"))
    with pytest.raises(BudgetExceeded):
        spent.structured(
            "interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire, node="x"
        )
    assert sent == []


@pytest.mark.parametrize(
    ("quote", "fields", "problem"),
    [
        (CLAUSE.text, {"unit_price": "1,250.00"}, None),
        (CLAUSE.text, {"unit_price": "1205"}, "figure that is not in the quoted"),
        ("Widget WD-100 costs less.", {"unit_price": "1250"}, "words that are not in the clause"),
        (CLAUSE.text, {"unit_price": "1250", "sku": "WD-200"}, "item code"),
    ],
)
def test_a_rule_must_be_borne_out_by_its_clause(
    quote: str, fields: dict[str, str], problem: str | None
) -> None:
    wire = PRICE.model_copy(update={"quote": quote, **fields})
    found = rule_problem(to_rule(wire, CLAUSE.id), CLAUSE, words_allowed=False)
    assert found is None if problem is None else problem in str(found)


class Readings(ScriptedProvider):
    """Gives a set answer per tier and remembers which were asked."""

    def __init__(self, cheap: list[RuleWire], strong: list[RuleWire]) -> None:
        self.answers = {"cheap": cheap, "strong": strong}
        self.asked: list[str] = []

    def structured(self, task: str, tier: Any, payload: Any, schema: Any) -> Any:
        self.asked.append(tier)
        return ClauseWire(rules=self.answers[tier]), Usage()


def test_a_wrong_figure_goes_to_the_strong_model_and_is_dropped_if_it_stays() -> None:
    wrong = PRICE.model_copy(update={"unit_price": "999"})
    fixed = Readings(cheap=[wrong], strong=[PRICE])
    rules, questions = read_rules(meter(fixed, None, []), CLAUSE, node="interpret")
    assert fixed.asked == ["cheap", "strong"]
    assert [r.clause_id for r in rules] == ["CON-9#2.1"]
    assert questions == []

    stuck = Readings(cheap=[wrong], strong=[wrong])
    rules, questions = read_rules(meter(stuck, None, []), CLAUSE, node="interpret")
    assert [(r.kind, getattr(r, "affects", None)) for r in rules] == [("ambiguous", "price")]
    assert [q.code for q in questions] == ["unverified_quote"]


@pytest.mark.parametrize("reading", [[], [PRICE.model_copy(update={"unit_price": "1"})]])
def test_a_model_that_disagrees_with_the_patterns_leaves_the_term_open(
    reading: list[RuleWire],
) -> None:
    model = Readings(cheap=reading, strong=reading)

    rules, _ = read_rules(meter(model, None, []), CLAUSE, node="interpret")

    assert model.asked == ["cheap", "strong"]
    [rule] = rules
    assert (rule.kind, getattr(rule, "reason", "")) == (
        "ambiguous",
        "two readings of CON-9#2.1 differ",
    )


def test_a_figure_spelt_out_in_the_quote_is_left_to_the_strong_model() -> None:
    clause = CLAUSE.model_copy(
        update={"text": "Price (250): Widget WD-100 costs two hundred and fifty dollars each."}
    )
    spelt = PRICE.model_copy(
        update={"quote": "Widget WD-100 costs two hundred and fifty", "unit_price": "250"}
    )
    both = Readings(cheap=[spelt], strong=[spelt])

    rules, questions = read_rules(meter(both, None, []), clause, node="interpret")

    assert both.asked == ["cheap", "strong"]
    assert len(rules) == 1 and questions == []


class Slow(ScriptedProvider):
    """A paid model that answers only once every caller has arrived."""

    id = "openai"
    cacheable = True

    def __init__(self) -> None:
        self.calls = 0

    def model(self, tier: str) -> str:
        return "gpt-6.2-sol"

    def structured(self, task: str, tier: str, payload: dict[str, Any], schema: Any) -> Any:
        self.calls += 1
        time.sleep(0.2)
        return schema.model_validate({"rules": []}), Usage(100, 8000)


# one attempt is reserved at 0.08, and there may be three
@pytest.mark.parametrize(("budget", "made"), [("0.20", 0), ("0.30", 1), ("0.50", 4)])
def test_calls_made_side_by_side_cannot_pass_the_budget(budget: str, made: int) -> None:
    provider = Slow()
    shared = meter(provider, None, [], budget_usd=Decimal(budget))

    def call(_: int) -> None:
        with contextlib.suppress(BudgetExceeded):
            shared.structured(
                "interpret_clause", "strong", {"heading": "h", "text": "t"}, ClauseWire, node="x"
            )

    with ThreadPoolExecutor(4) as threads:
        list(threads.map(call, range(4)))

    assert provider.calls == made
    assert shared.spent_usd <= Decimal(budget)
    assert shared.refused is (made < 4)


@pytest.mark.parametrize(
    ("text", "quote", "whole"),
    [
        ("A rebate of 15% applies to all goods.", "5% applies to all goods.", False),
        ("A rebate of 15% applies to all goods.", "15% applies", True),
        ("A rebate of 1.5% applies to all goods.", "5% applies", False),
        ("Widgets cost USD 1,250.00 per unit.", "250.00 per unit", False),
        ("Widgets cost USD 1,250.00 per unit.", "USD 1,250", False),
        ("Widgets cost USD 1,250.00 per unit.", "idgets cost", False),
        ("Widgets cost USD 1,250. Bolts cost USD 250.", "cost USD 250", True),
    ],
)
def test_a_quote_may_not_start_or_end_inside_a_word_or_number(
    text: str, quote: str, whole: bool
) -> None:
    clause = CLAUSE.model_copy(update={"text": text})
    wire = rule_wire(kind="fee_exclusion", quote=quote)
    problem = rule_problem(to_rule(wire, clause.id), clause, words_allowed=False)
    assert (problem is None) is whole


VAGUE_PRICE = CLAUSE.model_copy(
    update={"text": "Widget WD-100 is supplied at a fair price to be agreed."}
)


def test_an_ambiguous_term_the_model_leaves_out_stays_open() -> None:
    silent = Readings(cheap=[], strong=[])

    rules, _ = read_rules(meter(silent, None, []), VAGUE_PRICE, node="interpret")

    assert silent.asked == ["cheap", "strong"]
    [rule] = rules
    assert (rule.kind, getattr(rule, "affects", None)) == ("ambiguous", "price")


def test_a_doubt_the_strong_model_drops_stays_open() -> None:
    clause = CLAUSE.model_copy(update={"text": "Our usual loyalty terms are honoured."})
    doubt = rule_wire(
        kind="ambiguous", quote=clause.text, affects="discount", reason="no percentage given"
    )
    model = Readings(cheap=[doubt], strong=[])

    rules, _ = read_rules(meter(model, None, []), clause, node="interpret")

    assert model.asked == ["cheap", "strong"]
    assert [(r.kind, getattr(r, "reason", "")) for r in rules] == [
        ("ambiguous", "no percentage given")
    ]


def provider_answering(handle: Any) -> OpenAIProvider:
    settings = Settings(openai_api_key=SecretStr("test-key"))
    return OpenAIProvider(settings, httpx.Client(transport=httpx.MockTransport(handle)))


def failed_call(handle: Any, error: type[Exception]) -> tuple[Meter, Step]:
    steps: list[Step] = []
    metered = meter(provider_answering(handle), None, steps)
    with pytest.raises(error):
        metered.structured(
            "interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire, node="x"
        )
    [step] = steps
    return metered, step


def test_a_filtered_answer_is_a_schema_failure_that_is_billed() -> None:
    filtered = completion("")
    filtered["choices"][0]["finish_reason"] = "content_filter"

    _, step = failed_call(lambda request: httpx.Response(200, json=filtered), SchemaFailure)

    assert (step.input_tokens, step.output_tokens) == (1000, 200)


def raising(kind: type[httpx.TransportError]) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        raise kind("boom", request=request)

    return handle


@pytest.mark.parametrize(
    ("handle", "error"),
    [
        (raising(httpx.ReadTimeout), openai.APITimeoutError),
        (raising(httpx.ReadError), openai.APIConnectionError),
        (lambda request: httpx.Response(500, json={"error": {}}), openai.InternalServerError),
    ],
    ids=["timed-out", "connection-dropped", "server-error"],
)
def test_a_call_whose_usage_is_unknown_is_charged_the_worst_case(
    handle: Any, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openai._base_client.BaseClient._calculate_retry_timeout", lambda *a: 0)
    metered, step = failed_call(handle, error)

    # one attempt and two retries, each of which may have been billed
    assert step.output_tokens == 3 * 8000
    assert step.cost_usd > 3 * Decimal("0.004")
    assert metered.spent_usd == step.cost_usd


@pytest.mark.parametrize(
    ("handle", "error"),
    [
        (raising(httpx.ConnectError), openai.APIConnectionError),
        (raising(httpx.ConnectTimeout), openai.APITimeoutError),
        (lambda request: httpx.Response(401, json={"error": {}}), openai.AuthenticationError),
    ],
    ids=["refused", "never-connected", "bad-key"],
)
def test_a_call_that_reached_no_model_is_free(
    handle: Any, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openai._base_client.BaseClient._calculate_retry_timeout", lambda *a: 0)
    metered, step = failed_call(handle, error)

    assert (step.cost_usd, step.output_tokens, metered.spent_tokens) == (0, 0, 0)


def doubt_about(clause: Clause, affects: str) -> RuleWire:
    return rule_wire(kind="ambiguous", quote=clause.text, affects=affects, reason="unsure")


def test_a_definite_price_answers_a_doubt_that_names_no_item() -> None:
    model = Readings(cheap=[doubt_about(CLAUSE, "price")], strong=[PRICE])

    rules, _ = read_rules(meter(model, None, []), CLAUSE, node="interpret")

    assert [(r.kind, getattr(r, "sku", None)) for r in rules] == [("fixed_price", "WD-100")]


def test_a_doubt_the_patterns_share_outlives_a_definite_answer() -> None:
    clause = CLAUSE.model_copy(
        update={"text": "Our usual loyalty discount is honoured for customers of 5 years."}
    )
    given = rule_wire(kind="discount", quote=clause.text, percent="5", min_goods_subtotal="0")
    model = Readings(cheap=[doubt_about(clause, "discount")], strong=[given])

    rules, _ = read_rules(meter(model, None, []), clause, node="interpret")

    assert "ambiguous" in [r.kind for r in rules]


def test_an_answer_after_retries_is_charged_what_it_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("openai._base_client.BaseClient._calculate_retry_timeout", lambda *a: 0)
    replies = iter([500, 500, 200])

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(replies), json=completion('{"rules": []}'))

    steps: list[Step] = []
    meter(provider_answering(handle), None, steps).structured(
        "interpret_clause", "cheap", {"heading": "h", "text": "t"}, ClauseWire, node="x"
    )

    assert [(s.input_tokens, s.output_tokens) for s in steps] == [(1000, 200)]


def test_the_investigators_single_attempt_is_charged_once() -> None:
    steps: list[Step] = []
    metered = meter(provider_answering(raising(httpx.ReadTimeout)), None, steps)

    with pytest.raises(openai.APITimeoutError):
        metered.next_action([], [investigate.FINISH], node="investigate")

    assert [s.output_tokens for s in steps] == [8000]


def test_a_priced_fee_does_not_answer_a_doubt_about_fees_in_general() -> None:
    allowed = "The supplier may add a pallet fee of up to USD 10.00 per invoice."
    vague = "A fuel surcharge may also be added at the prevailing market rate."
    clause = CLAUSE.model_copy(update={"text": f"{allowed} {vague}"})
    pallet = rule_wire(kind="surcharge", quote=allowed, name="pallet fee", max_amount="10.00")
    doubt = rule_wire(kind="ambiguous", quote=vague, affects="surcharge", reason="no rate")
    model = Readings(cheap=[pallet, doubt], strong=[pallet])

    rules, _ = read_rules(meter(model, None, []), clause, node="interpret")

    assert sorted(r.kind for r in rules) == ["ambiguous", "surcharge"]
