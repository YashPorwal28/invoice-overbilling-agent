import json
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from overbilling import baseline, cli, engine
from overbilling.evals.gate import breaches
from overbilling.models import Assessment, Clause, Decision
from overbilling.pipeline import nodes
from overbilling.settings import Settings

THRESHOLDS = (Settings().evals_dir / "thresholds.yaml").read_text()


def overbilling(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["overbilling", *args])
    cli.main()


def baseline_report(monkeypatch: pytest.MonkeyPatch, path: Path) -> dict[str, Any]:
    overbilling(monkeypatch, "eval", "--variant", "baseline", "--split", "dev", "--out", str(path))
    report: dict[str, Any] = json.loads(path.read_text())
    return report


def test_the_healthy_checker_passes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "healthy.json"
    report = baseline_report(monkeypatch, path)

    overbilling(monkeypatch, "gate", "--report", str(path))

    short = report | {"complete": False, "stop_reason": "cost cap"}
    short["dataset"] = report["dataset"] | {"n": 40, "split": "heldout"}
    failed = breaches(short, THRESHOLDS)
    assert failed == [
        "split is heldout, thresholds are for dev",
        "the run is incomplete: cost cap",
        "n is 40, at least 110 invoices are needed",
        "the report has 110 cases for n 40",
    ]


def test_a_checker_that_ignores_amendments_is_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_force = engine._in_force

    def base_contract_only(clause: Clause, on: date) -> bool:
        return clause.amendment_no == 0 and in_force(clause, on)

    monkeypatch.setattr(engine, "_in_force", base_contract_only)
    path = tmp_path / "broken.json"
    baseline_report(monkeypatch, path)

    with pytest.raises(SystemExit) as stopped:
        overbilling(monkeypatch, "gate", "--report", str(path))

    assert stopped.value.code == 1
    printed = capsys.readouterr().out
    assert "invoice_precision is" in printed
    assert "false_disputes is" in printed


def test_missing_or_meaningless_figures_are_breaches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = baseline_report(monkeypatch, tmp_path / "healthy.json")
    metrics = report["metrics"] | {"dollar_error_total": float("nan"), "quote_validity": None}
    del metrics["false_holds"]
    bad = report | {"metrics": metrics, "cases": []}
    bad["dataset"] = report["dataset"] | {"version": "v0"}

    assert breaches(bad, THRESHOLDS) == [
        "version is v0, thresholds are for v1",
        "the report has 0 cases for n 110",
        "quote_validity is missing or not a number",
        "false_holds is missing or not a number",
        "dollar_error_total is missing or not a number",
    ]


def held(assessment: Assessment) -> Decision:
    return Decision.INSUFFICIENT_EVIDENCE


def held_if_clean(assessment: Assessment) -> Decision:
    decision = engine.decide(assessment)
    return Decision.INSUFFICIENT_EVIDENCE if decision is Decision.APPROVE else decision


@pytest.mark.parametrize(
    ("decide", "caught_by"),
    [
        (held, ["decision_accuracy", "false_holds", "invoice_recall"]),
        (held_if_clean, ["decision_accuracy", "false_holds"]),
    ],
)
def test_a_checker_that_holds_instead_of_deciding_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    decide: Callable[[Assessment], Decision],
    caught_by: list[str],
) -> None:
    monkeypatch.setattr(baseline, "decide", decide)

    failed = breaches(baseline_report(monkeypatch, tmp_path / "held.json"), THRESHOLDS)

    assert set(caught_by) <= {line.split()[0] for line in failed}


def test_doubled_finding_amounts_are_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assess = baseline.assess

    def doubled(*args: Any) -> Assessment:
        assessment = assess(*args)
        findings = [
            f.model_copy(update={"overbilled": f.overbilled * 2}) for f in assessment.findings
        ]
        return assessment.model_copy(update={"findings": findings})

    monkeypatch.setattr(baseline, "assess", doubled)

    failed = breaches(baseline_report(monkeypatch, tmp_path / "doubled.json"), THRESHOLDS)

    assert [line.split()[0] for line in failed] == ["finding_amounts"]


def test_a_header_the_cases_do_not_bear_out_is_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = baseline_report(monkeypatch, tmp_path / "healthy.json")
    first, second, *rest = report["cases"]
    other_data = report["dataset"] | {"manifest_sha256": "0" * 64}

    assert breaches(report | {"dataset": other_data}, THRESHOLDS) == [
        "the report was not made from the current data (manifest sha256 differs)"
    ]
    assert breaches(report | {"crashed": 2}, THRESHOLDS) == ["2 invoices crashed the checker"]
    assert breaches(report | {"cases": [first, first, *rest]}, THRESHOLDS) == [
        "the cases repeat an invoice id"
    ]
    assert breaches(report | {"cases": [second, *rest]}, THRESHOLDS) == [
        "the report has 109 cases for n 110"
    ]
    unknown = first | {"invoice_id": "INV-9999"}
    assert breaches(report | {"cases": [unknown, second, *rest]}, THRESHOLDS) == [
        "the cases name invoices that are not in the dev split: INV-9999"
    ]


def test_metrics_that_disagree_with_the_cases_are_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = baseline_report(monkeypatch, tmp_path / "healthy.json")
    swapped = {"approve": "dispute", "dispute": "approve"}
    cases = [
        case | {"decision": swapped.get(case["decision"], case["decision"])}
        for case in report["cases"]
    ]

    failed = breaches(report | {"cases": cases}, THRESHOLDS)

    assert {line.split()[0] for line in failed} >= {
        "decision_accuracy",
        "invoice_precision",
        "invoice_recall",
        "false_disputes",
        "wrongly_approved_usd",
    }
    assert all("the cases give" in line for line in failed)


def test_a_dirty_report_passes_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "dirty.json"
    path.write_text(json.dumps(baseline_report(monkeypatch, path) | {"dirty": True}))
    capsys.readouterr()

    overbilling(monkeypatch, "gate", "--report", str(path))

    printed = capsys.readouterr().out
    assert "uncommitted changes" in printed
    assert "Gate passed." in printed


def test_an_agent_that_cannot_find_clauses_fails_the_gate_command(
    database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(nodes, "search_clauses", lambda conn, **query: [])
    monkeypatch.setattr(nodes, "amendment_clauses", lambda *args: [])
    path = tmp_path / "agent.json"
    overbilling(monkeypatch, "eval", "--variant", "agent", "--split", "dev", "--out", str(path))

    done = subprocess.run(
        [sys.executable, "-m", "overbilling.cli", "gate", "--report", str(path)],
        capture_output=True,
        text=True,
    )

    assert done.returncode == 1, done.stderr
    for name in ("decision_accuracy", "invoice_recall", "retrieval_recall_at_k"):
        assert f"  - {name} is" in done.stdout
