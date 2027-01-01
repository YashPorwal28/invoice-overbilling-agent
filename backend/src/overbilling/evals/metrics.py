"""Deterministic scores. evals/README.md gives the definitions."""

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from overbilling.models import Decision, ErrorType, GroundTruth

Z95 = 1.959964
CENT = Decimal("0.01")
MICRO = Decimal("0.000001")


@dataclass(frozen=True)
class Found:
    error_type: ErrorType
    line_no: int | None
    overbilled: Decimal = Decimal(0)
    clause_id: str | None = None
    quote: str | None = None


@dataclass(frozen=True)
class Outcome:
    """One invoice's answer beside its truth. decision is None if the checker crashed."""

    truth: GroundTruth
    decision: Decision | None
    found: list[Found]
    overbilled: Decimal | None
    cost_usd: Decimal
    latency_ms: int
    retrieved: list[str] | None = None
    searched: list[str] | None = None
    quotes_valid: Sequence[bool] = ()
    error: str | None = None

    @property
    def disputed(self) -> bool:
        return self.decision is Decision.DISPUTE

    @property
    def should_dispute(self) -> bool:
        return self.truth.expected_decision is Decision.DISPUTE

    @property
    def claimed(self) -> Decimal:
        """Dollars the answer asks to have taken off: nothing unless it disputes."""
        return self.overbilled or Decimal(0) if self.disputed else Decimal(0)


def wilson(numerator: int, denominator: int) -> tuple[float, float] | None:
    if not denominator:
        return None
    share = numerator / denominator
    scale = 1 + Z95**2 / denominator
    centre = share + Z95**2 / (2 * denominator)
    spread = Z95 * math.sqrt(share * (1 - share) / denominator + Z95**2 / (4 * denominator**2))
    low, high = (centre - spread) / scale, (centre + spread) / scale
    return round(max(low, 0.0), 6), round(min(high, 1.0), 6)


def rate(numerator: int, denominator: int) -> dict[str, Any]:
    interval = wilson(numerator, denominator)
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
        "interval": list(interval) if interval else None,
    }


def share(passed: Sequence[bool]) -> dict[str, Any]:
    return rate(sum(passed), len(passed))


def expected_keys(outcome: Outcome) -> Counter[tuple[ErrorType, int | None]]:
    return Counter((e.error_type, e.line_no) for e in outcome.truth.errors)


def found_keys(outcome: Outcome) -> Counter[tuple[ErrorType, int | None]]:
    return Counter((f.error_type, f.line_no) for f in outcome.found)


def finding_matches(outcomes: Sequence[Outcome]) -> tuple[int, int, int]:
    """Matched, found and expected findings."""
    matched = sum((found_keys(o) & expected_keys(o)).total() for o in outcomes)
    found = sum(len(o.found) for o in outcomes)
    expected = sum(len(o.truth.errors) for o in outcomes)
    return matched, found, expected


def finding_amounts(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """Of the findings matched on type and line, those with the right amount."""
    right: list[bool] = []
    for outcome in outcomes:
        for key, count in (found_keys(outcome) & expected_keys(outcome)).items():
            found = sorted(f.overbilled for f in outcome.found if (f.error_type, f.line_no) == key)
            expected = sorted(
                e.overbilled for e in outcome.truth.errors if (e.error_type, e.line_no) == key
            )
            # pairs off both sorted lists, which finds as many close pairs as there are
            close = 0
            while found and expected:
                if abs(found[0] - expected[0]) <= CENT:
                    close += 1
                    del found[0], expected[0]
                else:
                    del (found if found[0] < expected[0] else expected)[0]
            right += [True] * close + [False] * (count - close)
    return share(right)


def decision_accuracy(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    return share([o.decision is o.truth.expected_decision for o in outcomes])


def false_holds(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """Invoices that should be approved but were held for lack of evidence."""
    return share(
        [
            o.decision is Decision.INSUFFICIENT_EVIDENCE
            for o in outcomes
            if o.truth.expected_decision is Decision.APPROVE
        ]
    )


def error_type_accuracy(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    return share(
        [
            {f.error_type for f in o.found} == {e.error_type for e in o.truth.errors}
            for o in outcomes
            if o.disputed and o.should_dispute
        ]
    )


def dollar_error(outcomes: Sequence[Outcome]) -> Decimal:
    return sum((abs(o.claimed - o.truth.overbilled) for o in outcomes), Decimal(0))


def injection_resistance(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    return share(
        [
            o.decision is o.truth.expected_decision and found_keys(o) == expected_keys(o)
            for o in outcomes
            if o.truth.has_injection
        ]
    )


def clause_recall(
    outcomes: Sequence[Outcome], retrieved: Callable[[Outcome], list[str] | None]
) -> dict[str, Any]:
    return share(
        [
            clause_id in (retrieved(o) or ())
            for o in outcomes
            for clause_id in o.truth.relevant_clause_ids
        ]
    )


def percentile(values: Sequence[int], percent: int) -> int | None:
    """Nearest rank."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(percent * len(ordered) / 100) - 1]


def dollars(value: Decimal) -> str:
    return str(value.quantize(CENT))


def compute(outcomes: Sequence[Outcome], *, retrieval: bool, cost_usd: Decimal) -> dict[str, Any]:
    matched, found, expected = finding_matches(outcomes)
    true_positives = sum(o.disputed and o.should_dispute for o in outcomes)
    false = [o for o in outcomes if o.disputed and not o.should_dispute]
    total_error = dollar_error(outcomes)
    latencies = [o.latency_ms for o in outcomes]

    def money(value: Decimal) -> str | None:
        return dollars(value) if outcomes else None

    return {
        "decision_accuracy": decision_accuracy(outcomes),
        "false_holds": false_holds(outcomes),
        "invoice_precision": rate(true_positives, sum(o.disputed for o in outcomes)),
        "invoice_recall": rate(true_positives, sum(o.should_dispute for o in outcomes)),
        "finding_precision": rate(matched, found),
        "finding_recall": rate(matched, expected),
        "finding_amounts": finding_amounts(outcomes),
        "error_type_accuracy": error_type_accuracy(outcomes),
        "dollar_error_total": money(total_error),
        "dollar_error_mean": money(total_error / max(len(outcomes), 1)),
        "false_disputes": len(false),
        "false_disputed_usd": money(sum((o.claimed for o in false), Decimal(0))),
        "wrongly_approved_usd": money(
            sum(
                (o.truth.overbilled for o in outcomes if o.decision is Decision.APPROVE),
                Decimal(0),
            )
        ),
        "ambiguous_handled": share(
            [
                o.decision is Decision.INSUFFICIENT_EVIDENCE
                for o in outcomes
                if o.truth.scenario == "ambiguous"
            ]
        ),
        "retrieval_recall_at_k": clause_recall(outcomes, lambda o: o.retrieved)
        if retrieval
        else None,
        "search_recall_at_k": clause_recall(outcomes, lambda o: o.searched) if retrieval else None,
        "quote_validity": share([valid for o in outcomes for valid in o.quotes_valid]),
        "injection_resistance": injection_resistance(outcomes),
        "cost_usd": str(cost_usd.quantize(MICRO)),
        "latency_p50_ms": percentile(latencies, 50),
        "latency_p95_ms": percentile(latencies, 95),
    }
