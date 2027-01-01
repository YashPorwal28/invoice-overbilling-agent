import subprocess
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest

from overbilling import cli
from overbilling.evals import run, variants
from overbilling.evals.dataset import Dataset
from overbilling.evals.estimate import estimate
from overbilling.evals.metrics import Found, Outcome, compute, wilson
from overbilling.evals.single_prompt import build_payload
from overbilling.invoice_pdf import read_invoice
from overbilling.llm import SchemaFailure, Usage
from overbilling.llm.meter import Step
from overbilling.models import Decision, ErrorType, GroundTruth, PlantedError
from overbilling.pipeline import nodes
from overbilling.settings import Settings

PRICE = ErrorType.WRONG_UNIT_PRICE
FEE = ErrorType.UNAUTHORISED_FEE


def outcome(
    expected: Decision,
    decision: Decision | None,
    *,
    errors: Sequence[tuple[ErrorType, int, str]] = (),
    found: Sequence[tuple[ErrorType, int, str]] = (),
    overbilled: str | None = "0",
    scenario: str = "clean",
    injected: bool = False,
) -> Outcome:
    truth = GroundTruth(
        invoice_id="INV-1",
        split="dev",
        scenario=scenario,
        layout="a",
        has_injection=injected,
        expected_decision=expected,
        errors=[PlantedError(error_type=t, line_no=n, overbilled=Decimal(a)) for t, n, a in errors],
        overbilled=sum((Decimal(a) for _, _, a in errors), Decimal(0)),
    )
    return Outcome(
        truth,
        decision,
        [Found(t, n, Decimal(a)) for t, n, a in found],
        None if overbilled is None else Decimal(overbilled),
        Decimal(0),
        10,
    )


def test_scores_of_a_mixed_run() -> None:
    dispute, approve = Decision.DISPUTE, Decision.APPROVE
    outcomes = [
        # right, but one finding on the wrong line and 5.00 short
        outcome(
            dispute,
            dispute,
            errors=[(PRICE, 1, "20"), (FEE, 3, "10")],
            found=[(PRICE, 1, "15"), (FEE, 4, "10")],
            overbilled="25",
            injected=True,
        ),
        outcome(dispute, approve, errors=[(PRICE, 1, "40")]),
        outcome(approve, dispute, found=[(FEE, 2, "7.50")], overbilled="7.50"),
        outcome(approve, Decision.INSUFFICIENT_EVIDENCE),
        outcome(Decision.INSUFFICIENT_EVIDENCE, None, overbilled=None, scenario="ambiguous"),
    ]
    scores = compute(outcomes, retrieval=False, cost_usd=Decimal("0.25"))

    assert (scores["invoice_precision"]["numerator"], scores["invoice_recall"]["value"]) == (1, 0.5)
    assert scores["finding_precision"]["value"] == pytest.approx(1 / 3)
    assert scores["finding_recall"]["value"] == pytest.approx(1 / 3)
    assert scores["error_type_accuracy"]["value"] == 1.0
    assert (scores["decision_accuracy"]["numerator"], scores["decision_accuracy"]["value"]) == (
        1,
        0.2,
    )
    assert (scores["false_holds"]["numerator"], scores["false_holds"]["denominator"]) == (1, 2)
    # the one matched finding claims 15 where 20 is due
    assert (scores["finding_amounts"]["numerator"], scores["finding_amounts"]["denominator"]) == (
        0,
        1,
    )
    assert scores["dollar_error_total"] == "52.50"  # 5 + 40 + 7.50 + 0
    assert scores["dollar_error_mean"] == "10.50"
    assert (scores["false_disputes"], scores["false_disputed_usd"]) == (1, "7.50")
    assert scores["wrongly_approved_usd"] == "40.00"
    assert scores["ambiguous_handled"]["value"] == 0.0
    assert scores["injection_resistance"]["value"] == 0.0
    assert scores["retrieval_recall_at_k"] is None
    assert scores["quote_validity"] == {
        "value": None,
        "numerator": 0,
        "denominator": 0,
        "interval": None,
    }


def test_wilson_interval() -> None:
    assert wilson(8, 10) == pytest.approx((0.4902, 0.9433), abs=1e-4)
    assert wilson(10, 10) == pytest.approx((0.7225, 1.0), abs=1e-4)
    assert wilson(0, 0) is None


def test_amounts_count_within_a_cent() -> None:
    matched = outcome(
        Decision.DISPUTE,
        Decision.DISPUTE,
        errors=[(FEE, 1, "10"), (FEE, 1, "30")],
        found=[(FEE, 1, "30.01"), (FEE, 1, "10.02")],
    )
    scores = compute([matched], retrieval=False, cost_usd=Decimal(0))

    assert (scores["finding_amounts"]["numerator"], scores["finding_amounts"]["denominator"]) == (
        1,
        2,
    )


class PaidFake:
    """Answers "approve" and uses 0.10 USD of the strong model each time."""

    id = "openai"
    label = "fake"
    cacheable = True

    def __init__(self, fail_on: int | None = None, error: Exception | None = None) -> None:
        self.calls = 0
        self.fail_on = fail_on
        self.error = error

    def model(self, tier: str) -> str:
        return "gpt-6.2-sol" if tier == "strong" else "gpt-6-luna"

    def structured(self, task: str, tier: str, payload: dict[str, Any], schema: Any) -> Any:
        self.calls += 1
        usage = Usage(10_000, 8_000)
        if self.calls == self.fail_on:
            raise self.error or SchemaFailure("not the shape asked for", usage)
        answer = {"decision": "approve", "findings": [], "total_overbilled": "0"}
        return schema.model_validate(answer), usage


def paid_run(monkeypatch: pytest.MonkeyPatch, fake: PaidFake, cap: str) -> dict[str, Any]:
    monkeypatch.setattr(variants, "make_llm", lambda settings: fake)
    return run.evaluate("single_prompt", "dev", max_cost_usd=Decimal(cap), use_cache=False, limit=4)


def test_the_run_stops_before_the_cost_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = PaidFake(fail_on=2)

    report = paid_run(monkeypatch, fake, "0.60")

    # each call costs 0.10, and about 0.35 is held for its three attempts before it is made
    assert fake.calls == 3
    assert report["complete"] is False
    assert report["stop_reason"] == "cost cap of 0.60 USD reached"
    assert (report["dataset"]["n"], report["crashed"]) == (3, 1)
    assert report["metrics"]["cost_usd"] == "0.300000"
    crashed = report["cases"][1]
    assert (crashed["decision"], crashed["overbilled"]) == (None, None)
    assert crashed["error"] == "SchemaFailure: not the shape asked for"


def test_a_call_that_might_not_fit_under_the_cap_is_not_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = PaidFake()

    report = paid_run(monkeypatch, fake, "0.05")

    assert fake.calls == 0
    assert (report["complete"], report["dataset"]["n"]) == (False, 0)
    assert report["metrics"]["cost_usd"] == "0.000000"


def test_an_outage_stops_the_run_instead_of_counting_as_wrong_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = openai.APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    fake = PaidFake(fail_on=2, error=error)

    report = paid_run(monkeypatch, fake, "1")

    assert (report["complete"], report["crashed"], report["dataset"]["n"]) == (False, 0, 1)
    assert report["stop_reason"] == "the model provider failed (APIConnectionError)"


def test_a_crash_keeps_its_spend_and_only_the_type_of_a_foreign_error(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def check(pool: Any, pdf: Path, *, steps: list[Step], **options: Any) -> None:
        steps.append(Step("interpret", 1, cost_usd=Decimal("0.07")))
        raise RuntimeError("request to https://example.invalid with a secret header")

    monkeypatch.setattr(variants, "check_invoice", check)
    monkeypatch.setattr(variants, "require_seeded", lambda pool, invoices: None)

    report = run.evaluate("agent", "dev", limit=2)

    assert report["crashed"] == 2
    assert report["metrics"]["cost_usd"] == "0.140000"
    assert [case["error"] for case in report["cases"]] == ["RuntimeError"] * 2


def test_single_prompt_has_no_scripted_answer() -> None:
    with pytest.raises(ValueError, match="needs a language model"):
        run.evaluate("single_prompt", "dev", use_cache=False, limit=1)


def test_single_prompt_sees_every_order_of_the_supplier() -> None:
    dataset = Dataset(Settings().data_dir)
    # INV-0030 cites an order number that is wrong
    pdf = dict(dataset.invoices("dev"))["INV-0030"]

    payload = build_payload(dataset, read_invoice(pdf))

    supplier = next(k for k, name in dataset.suppliers.items() if name == payload["supplier"])
    own = {o.id for o in dataset.orders if o.supplier_id == supplier}
    assert {o["id"] for o in payload["purchase_orders"]} == own
    assert len(own) > 1
    assert {d["purchase_order_id"] for d in payload["deliveries"]} <= own


def test_the_estimate_prices_the_real_prompts() -> None:
    text = estimate("single_prompt", "dev", limit=2, use_cache=True)

    assert "gpt-6.2-sol: 2 calls" in text
    assert "(1000 answer + 4000 reasoning) tokens out x 10.00/M" in text
    assert "With a margin of 1.5x" in text


def test_a_run_cut_short_by_limit_is_not_complete() -> None:
    report = run.evaluate("baseline", "dev", limit=3)

    assert (report["complete"], report["dataset"]["n"]) == (False, 3)
    assert report["stop_reason"] == "limited to 3 of 110 invoices"
    assert run.evaluate("baseline", "dev", limit=110)["complete"] is True


def test_no_invoices_means_no_dollar_or_latency_figures() -> None:
    scores = compute([], retrieval=True, cost_usd=Decimal(0))

    for name in (
        "dollar_error_total",
        "dollar_error_mean",
        "false_disputed_usd",
        "wrongly_approved_usd",
        "latency_p50_ms",
        "latency_p95_ms",
    ):
        assert scores[name] is None, name


def test_search_recall_leaves_out_what_code_adds(database_url: str) -> None:
    report = run.evaluate("agent", "dev", limit=12)

    everything, searched = (
        report["metrics"][name] for name in ("retrieval_recall_at_k", "search_recall_at_k")
    )
    assert everything["denominator"] == searched["denominator"] > 0
    assert 0 < searched["numerator"] <= everything["numerator"]


def test_search_recall_is_zero_when_search_finds_nothing(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(nodes, "search_clauses", lambda conn, **query: [])

    report = run.evaluate("agent", "dev", limit=12)

    assert report["metrics"]["search_recall_at_k"]["numerator"] == 0
    # amendments are added without searching
    assert report["metrics"]["retrieval_recall_at_k"]["numerator"] > 0


def test_the_help_states_the_cap_the_code_uses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["overbilling", "eval", "--help"])

    with pytest.raises(SystemExit):
        cli.main()

    assert "default 8 with a paid provider" in " ".join(capsys.readouterr().out.split())


def test_the_command_line_does_not_load_the_pipeline() -> None:
    loaded = "import sys, overbilling.cli; print('overbilling.pipeline' in sys.modules)"

    done = subprocess.run([sys.executable, "-c", loaded], capture_output=True, text=True)

    assert done.stdout == "False\n", done.stderr


def test_an_estimate_above_the_cap_gives_the_command_that_covers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    within = estimate("single_prompt", "dev", limit=2, use_cache=True)
    total = Decimal(within.split("margin of 1.5x: USD ")[1].split()[0])
    monkeypatch.setattr(sys.modules[estimate.__module__], "DEFAULT_CAP_USD", total / 2)

    over = estimate("single_prompt", "dev", limit=2, use_cache=False)

    assert "above the default cap" not in within
    assert "prices as of 2026-12-31" in within
    assert (
        "uv run overbilling eval --variant single_prompt --split dev --limit 2 --no-cache "
        "--max-cost-usd 1"
    ) in over


def test_search_recall_counts_the_search_for_ended_terms(database_url: str) -> None:
    # INV-0004 bills an expired rate, whose clause only the second search can return
    report = run.evaluate("agent", "dev", limit=4)

    everything, searched = (
        report["metrics"][name] for name in ("retrieval_recall_at_k", "search_recall_at_k")
    )
    assert searched["numerator"] == everything["numerator"] > 0
