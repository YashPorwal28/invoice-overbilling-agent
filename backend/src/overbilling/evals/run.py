"""Runs a variant over a split and writes the report."""

import json
import logging
import subprocess
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from overbilling.engine import quote_is_verbatim
from overbilling.evals import DEFAULT_CAP_USD
from overbilling.evals.dataset import Dataset
from overbilling.evals.metrics import MICRO, Found, Outcome, compute, dollars
from overbilling.evals.variants import (
    SCRIPTED_LABEL,
    CheckFailed,
    ProviderDown,
    Variant,
    open_variant,
)
from overbilling.llm import SchemaFailure
from overbilling.llm.meter import BudgetExceeded, UnknownModel, elapsed_ms
from overbilling.models import GroundTruth, PlantedError
from overbilling.pipeline.nodes import BadPdf
from overbilling.settings import ROOT, Settings

log = logging.getLogger(__name__)

# errors whose messages this project writes itself, so they are safe to keep in a report
OWN_ERRORS = (SchemaFailure, BadPdf, BudgetExceeded, UnknownModel)


def _quotes_valid(dataset: Dataset, findings: list[Found]) -> list[bool]:
    checks = []
    for finding in findings:
        if finding.quote:
            clause = dataset.clause(finding.clause_id or "")
            checks.append(clause is not None and quote_is_verbatim(finding.quote, clause.text))
    return checks


def _describe(error: Exception) -> str:
    name = type(error).__name__
    return f"{name}: {error}"[:200] if isinstance(error, OWN_ERRORS) else name


def _grade(
    dataset: Dataset, variant: Variant, cases: list[GroundTruth], cap: Decimal | None
) -> tuple[list[Outcome], Decimal, str | None]:
    """The graded invoices, what was spent, and why the run stopped early if it did."""
    pdfs = {x: pdf for split in {c.split for c in cases} for x, pdf in dataset.invoices(split)}
    outcomes: list[Outcome] = []
    spent = largest = Decimal(0)
    capped = f"cost cap of {cap} USD reached"
    for truth in cases:
        budget = None
        if cap is not None:
            budget = cap - spent
            if budget <= 0 or largest > budget:
                return outcomes, spent, capped
        started = time.monotonic()
        try:
            answer = variant.check(pdfs[truth.invoice_id], budget)
        except ProviderDown as error:
            return outcomes, spent + error.cost_usd, f"the model provider failed ({error})"
        except (UnknownModel, psycopg.OperationalError):
            raise
        except Exception as error:
            cause, cost = error, Decimal(0)
            if isinstance(error, CheckFailed):
                cause, cost = error.cause, error.cost_usd
            log.warning("%s crashed the checker", truth.invoice_id, exc_info=True)
            spent += cost
            largest = max(largest, cost)
            outcomes.append(
                Outcome(
                    truth,
                    None,
                    [],
                    None,
                    cost,
                    elapsed_ms(started),
                    error=_describe(cause),
                )
            )
            continue
        latency = elapsed_ms(started)
        spent += answer.cost_usd
        largest = max(largest, answer.cost_usd)
        if answer.cut_off:
            return outcomes, spent, capped
        outcomes.append(
            Outcome(
                truth,
                answer.decision,
                answer.findings,
                answer.overbilled,
                answer.cost_usd,
                latency,
                answer.retrieved,
                answer.searched,
                _quotes_valid(dataset, answer.findings),
            )
        )
    return outcomes, spent, None


def _errors(errors: Sequence[Found | PlantedError]) -> list[dict[str, Any]]:
    return [
        {"error_type": e.error_type, "line_no": e.line_no, "overbilled": dollars(e.overbilled)}
        for e in errors
    ]


def _case(outcome: Outcome) -> dict[str, Any]:
    truth = outcome.truth
    case = {
        "invoice_id": truth.invoice_id,
        "scenario": truth.scenario,
        "expected_decision": truth.expected_decision,
        "decision": outcome.decision,
        "expected_errors": _errors(truth.errors),
        "found_errors": _errors(outcome.found),
        "expected_overbilled": dollars(truth.overbilled),
        "overbilled": None if outcome.overbilled is None else dollars(outcome.overbilled),
        "cost_usd": str(outcome.cost_usd.quantize(MICRO)),
        "latency_ms": outcome.latency_ms,
    }
    if outcome.error:
        case["error"] = outcome.error
    return case


def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def evaluate(
    name: str,
    split: str,
    *,
    limit: int | None = None,
    max_cost_usd: Decimal | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    dataset = Dataset(Settings().data_dir)
    truths = dataset.truth(split)
    cases = truths[:limit]
    commit = _git("rev-parse", "HEAD")
    # earlier reports lying in the tree do not change what is being measured
    changes = _git("status", "--porcelain", "--", ".", ":(exclude)evals/reports")
    with open_variant(name, split, dataset, use_cache=use_cache) as variant:
        cap = max_cost_usd
        if cap is None and variant.paid:
            cap = DEFAULT_CAP_USD
        outcomes, spent, stop_reason = _grade(dataset, variant, cases, cap)
    if stop_reason is None and len(cases) < len(truths):
        stop_reason = f"limited to {len(cases)} of {len(truths)} invoices"
    now = datetime.now(UTC)
    return {
        "id": f"{now:%Y%m%dT%H%M%SZ}-{name}-{split}-{variant.provider}",
        "created_at": now.isoformat(timespec="seconds"),
        "commit": commit or "unknown",
        "dirty": changes != "",
        "variant": name,
        "provider": variant.provider,
        "models": variant.models,
        "dataset": {
            "version": dataset.version,
            "manifest_sha256": dataset.manifest_sha256,
            "split": split,
            "n": len(outcomes),
            "scenarios": dict(sorted(Counter(o.truth.scenario for o in outcomes).items())),
        },
        "crashed": sum(o.error is not None for o in outcomes),
        "complete": stop_reason is None,
        "stop_reason": stop_reason,
        "metrics": compute(outcomes, retrieval=name == "agent", cost_usd=spent),
        "cases": [_case(o) for o in outcomes],
    }


def write(report: dict[str, Any], path: Path | None = None) -> Path:
    path = path or Settings().evals_dir / "reports" / f"{report['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n")
    return path


def summary(report: dict[str, Any]) -> str:
    dataset = report["dataset"]
    scripted = report["provider"] == "scripted"
    provider = SCRIPTED_LABEL if scripted else report["provider"]
    lines = [
        f"{report['variant']} on {dataset['split']} ({dataset['version']}), "
        f"{dataset['n']} invoices, provider: {provider}",
    ]
    if scripted:
        lines.append(
            f"This run uses the {SCRIPTED_LABEL}. It checks that the pipeline works; "
            "it is not a measure of model quality."
        )
    if not report["complete"]:
        lines.append(f"INCOMPLETE: {report['stop_reason']}")
    if crashed := report["crashed"]:
        lines.append(f"{crashed} invoices crashed the checker and count as wrong answers.")
    for name, value in report["metrics"].items():
        if isinstance(value, dict):
            if value["value"] is None:
                shown = "n/a"
            else:
                low, high = value["interval"]
                shown = (
                    f"{value['value']:.1%} ({value['numerator']} of {value['denominator']}; "
                    f"95% {low:.1%} to {high:.1%})"
                )
        else:
            shown = "n/a" if value is None else str(value)
        lines.append(f"  {name:24} {shown}")
    return "\n".join(lines)
