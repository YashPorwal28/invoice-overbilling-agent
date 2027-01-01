"""Fails a report that falls below the recorded thresholds."""

from decimal import Decimal, InvalidOperation
from typing import Any

import yaml

from overbilling.evals.dataset import Dataset
from overbilling.evals.metrics import Found, Outcome, compute
from overbilling.models import Decision, ErrorType, GroundTruth
from overbilling.settings import Settings

# metrics the cases determine exactly; amounts in cases are rounded to cents, so sums over
# predicted amounts are left out
RECOMPUTED = (
    "decision_accuracy",
    "false_holds",
    "invoice_precision",
    "invoice_recall",
    "finding_precision",
    "finding_recall",
    "error_type_accuracy",
    "false_disputes",
    "wrongly_approved_usd",
    "ambiguous_handled",
    "injection_resistance",
)


def _number(metric: Any) -> Decimal | None:
    """The figure a metric holds, or None if it is missing or not a finite number."""
    value = metric.get("value") if isinstance(metric, dict) else metric
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _case_problems(
    cases: list[dict[str, Any]], n: int | None, truths: dict[str, GroundTruth], split: str
) -> list[str]:
    ids = [case["invoice_id"] for case in cases]
    problems = []
    if len(cases) != n:
        problems.append(f"the report has {len(cases)} cases for n {n}")
    if len(set(ids)) < len(ids):
        problems.append("the cases repeat an invoice id")
    if unknown := sorted(set(ids) - truths.keys()):
        problems.append(
            f"the cases name invoices that are not in the {split} split: {', '.join(unknown)}"
        )
    return problems


def _outcome(case: dict[str, Any], truth: GroundTruth) -> Outcome:
    decision, overbilled = case["decision"], case["overbilled"]
    return Outcome(
        truth,
        None if decision is None else Decision(decision),
        [
            Found(ErrorType(e["error_type"]), e["line_no"], Decimal(e["overbilled"]))
            for e in case["found_errors"]
        ],
        None if overbilled is None else Decimal(overbilled),
        Decimal(case["cost_usd"]),
        case["latency_ms"],
    )


def _disagreements(metrics: dict[str, Any], outcomes: list[Outcome]) -> list[str]:
    actual = compute(outcomes, retrieval=False, cost_usd=Decimal(0))
    return [
        f"{name} is {reported}, but the cases give {_number(actual[name])}"
        for name in RECOMPUTED
        if (reported := _number(metrics.get(name))) is not None
        and reported != _number(actual[name])
    ]


def breaches(report: dict[str, Any], thresholds_yaml: str) -> list[str]:
    """Every way the report fails; an empty list means it passes."""
    variant, provider = report.get("variant"), report.get("provider")
    limits = yaml.safe_load(thresholds_yaml).get(variant, {}).get(provider)
    if limits is None:
        return [f"there are no thresholds for variant {variant} with provider {provider}"]

    failed = []
    current = Dataset(Settings().data_dir)
    dataset = report.get("dataset") or {}
    for field, wanted in (("split", limits["split"]), ("version", limits["dataset_version"])):
        if dataset.get(field) != wanted:
            failed.append(f"{field} is {dataset.get(field)}, thresholds are for {wanted}")
    if dataset.get("manifest_sha256") != current.manifest_sha256:
        failed.append("the report was not made from the current data (manifest sha256 differs)")
    if not report.get("complete"):
        failed.append(f"the run is incomplete: {report.get('stop_reason')}")
    if (dataset.get("n") or 0) < limits["min_n"]:
        failed.append(f"n is {dataset.get('n')}, at least {limits['min_n']} invoices are needed")
    cases = report.get("cases") or []
    errored = sum("error" in case for case in cases)
    if report.get("crashed") != 0 or errored:
        failed.append(f"{report.get('crashed') or errored} invoices crashed the checker")

    metrics = report.get("metrics") or {}
    truths = {truth.invoice_id: truth for truth in current.truth(limits["split"])}
    if problems := _case_problems(cases, dataset.get("n"), truths, limits["split"]):
        failed += problems
    else:
        outcomes = [_outcome(case, truths[case["invoice_id"]]) for case in cases]
        failed += _disagreements(metrics, outcomes)
    for bound, words in (("min", "at least"), ("max", "at most")):
        for name, limit in limits[bound].items():
            value = _number(metrics.get(name))
            if value is None:
                failed.append(f"{name} is missing or not a number")
            elif (value < Decimal(str(limit))) if bound == "min" else (value > Decimal(str(limit))):
                failed.append(f"{name} is {value}, {words} {limit} is allowed")
    return failed
