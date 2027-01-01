"""The three checkers under test, each turned into the same kind of answer."""

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import openai
import psycopg
from psycopg_pool import ConnectionPool

from overbilling import baseline, db
from overbilling.engine import CaseFile
from overbilling.evals import single_prompt
from overbilling.evals.dataset import Dataset
from overbilling.evals.metrics import Found
from overbilling.invoice_pdf import read_invoice
from overbilling.llm import make_llm, prompts
from overbilling.llm.meter import BUDGET_USD, BudgetExceeded, Meter, Step, UnknownModel
from overbilling.models import Assessment, Decision
from overbilling.pipeline.service import check_invoice
from overbilling.settings import Settings

SCRIPTED_LABEL = "scripted demo provider"
# failures of the service, which say nothing about the checker
OUTAGES = (
    openai.AuthenticationError,
    openai.PermissionDeniedError,
    openai.NotFoundError,
    openai.RateLimitError,
    openai.APIConnectionError,
    openai.InternalServerError,
)
OUTAGE_NAMES = {error.__name__ for error in (*OUTAGES, openai.APITimeoutError)}


class CheckFailed(Exception):
    def __init__(self, cause: Exception, cost_usd: Decimal) -> None:
        super().__init__(type(cause).__name__)
        self.cause = cause
        self.cost_usd = cost_usd


class ProviderDown(Exception):
    def __init__(self, name: str, cost_usd: Decimal) -> None:
        super().__init__(name)
        self.cost_usd = cost_usd


def _outage(steps: list[Step]) -> str | None:
    """An outage recorded in the trace, including one the investigator swallowed."""
    for step in steps:
        name = str(step.detail.get("error"))
        # the investigator's requests run against its own deadline
        deadline = step.node == "investigate" and name == "APITimeoutError"
        if step.status == "error" and name in OUTAGE_NAMES and not deadline:
            return name
    return None


def _cost(steps: list[Step]) -> Decimal:
    return sum((step.cost_usd for step in steps), Decimal(0))


@dataclass(frozen=True)
class Answer:
    decision: Decision
    findings: list[Found]
    overbilled: Decimal
    cost_usd: Decimal = Decimal(0)
    retrieved: list[str] | None = None
    searched: list[str] | None = None
    # the cost cap stopped this check part way, so it says nothing about the checker
    cut_off: bool = False


@dataclass(frozen=True)
class Variant:
    provider: str
    check: Callable[[Path, Decimal | None], Answer]
    models: dict[str, Any] = field(default_factory=dict)

    @property
    def paid(self) -> bool:
        return self.provider not in ("none", "scripted")


def _findings(assessment: Assessment) -> list[Found]:
    return [
        Found(f.error_type, f.line_no, f.overbilled, f.clause_id, f.quote)
        for f in assessment.findings
    ]


def _amount(text: str) -> Decimal:
    value = Decimal(text.replace(",", ""))
    if not value.is_finite():
        raise ValueError("not an amount")
    return value


def _baseline(dataset: Dataset) -> Variant:
    def check(pdf: Path, budget: Decimal | None) -> Answer:
        parsed = read_invoice(pdf)
        clauses, case = [], CaseFile(None, [], [])
        if parsed.invoice:
            supplier = baseline.match_supplier(parsed.invoice.supplier_name, dataset.suppliers)
            clauses = dataset.supplier_clauses(supplier)
            case = baseline.case_for(
                parsed.invoice,
                dataset.suppliers,
                dataset.orders,
                dataset.deliveries,
                dataset.past_invoices,
            )
        assessment, decision = baseline.check(parsed, clauses, case)
        return Answer(decision, _findings(assessment), assessment.overbilled)

    return Variant("none", check)


def _models(settings: Settings, provider: str, tasks: list[str]) -> dict[str, Any]:
    scripted = provider == "scripted"
    models: dict[str, Any] = {
        "cheap": "scripted" if scripted else settings.llm_cheap_model,
        "strong": "scripted" if scripted else settings.llm_strong_model,
        "prompt_versions": {task: prompts.version(task) for task in tasks},
    }
    if scripted:
        models["label"] = SCRIPTED_LABEL
    return models


def _searched(steps: list[Step]) -> list[str]:
    """What search returned, without the clauses the code adds to a run by itself."""
    # calculate's own search is the one for ended terms
    keys = ("search_clause_ids", "lapsed_clause_ids")
    return sorted({c for step in steps for key in keys for c in step.detail.get(key, [])})


def require_seeded(pool: ConnectionPool, invoices: list[tuple[str, Path]]) -> None:
    with pool.connection() as conn:
        stored: dict[str, str] = dict(conn.execute("SELECT id, sha256 FROM invoices").fetchall())
    stale = [
        key
        for key, pdf in invoices
        if stored.get(key) != hashlib.sha256(pdf.read_bytes()).hexdigest()
    ]
    if stale:
        raise ValueError(
            f"The database does not hold this dataset ({len(stale)} invoices differ, such as "
            f"{stale[0]}). Run `overbilling reset` and `overbilling seed`."
        )


def _agent(pool: ConnectionPool, *, use_cache: bool) -> Variant:
    settings = Settings()

    def check(pdf: Path, budget: Decimal | None) -> Answer:
        limit = BUDGET_USD if budget is None else min(budget, BUDGET_USD)
        steps: list[Step] = []
        try:
            result = check_invoice(pool, pdf, use_cache=use_cache, budget_usd=limit, steps=steps)
        except (UnknownModel, psycopg.OperationalError):
            raise
        except Exception as error:
            if isinstance(error, OUTAGES) or _outage(steps):
                raise ProviderDown(type(error).__name__, _cost(steps)) from error
            raise CheckFailed(error, _cost(steps)) from error
        if outage := _outage(result.trace):
            raise ProviderDown(outage, result.cost_usd)
        return Answer(
            result.decision,
            _findings(result.assessment),
            result.assessment.overbilled,
            result.cost_usd,
            result.retrieved_clause_ids,
            _searched(result.trace),
            cut_off=limit < BUDGET_USD and result.budget_refused,
        )

    models = _models(settings, settings.provider, ["read_invoice", "interpret_clause"])
    models["prompt_versions"]["investigate"] = prompts.version("investigate")
    if settings.provider != "scripted":
        models["embedding"] = settings.embedding_model
    models["cache"] = use_cache and settings.provider != "scripted"
    return Variant(settings.provider, check, models)


def _single_prompt(dataset: Dataset, pool: ConnectionPool | None) -> Variant:
    settings = Settings()
    llm = make_llm(settings)
    if llm.id == "scripted":
        raise ValueError(
            "single_prompt needs a language model: set OPENAI_API_KEY in .env. "
            "The scripted demo provider has no answer for it. `--estimate` works without a key."
        )

    def check(pdf: Path, budget: Decimal | None) -> Answer:
        limit = BUDGET_USD if budget is None else min(budget, BUDGET_USD)
        steps: list[Step] = []
        # the embedding model is only priced here, never called
        meter = Meter(llm, settings.embedding_model, steps.append, pool=pool, budget_usd=limit)
        try:
            reply = meter.structured(
                single_prompt.TASK,
                "strong",
                single_prompt.build_payload(dataset, read_invoice(pdf)),
                single_prompt.CheckAnswer,
                node=single_prompt.TASK,
            )
            findings = [
                Found(f.error_type, f.line_no, _amount(f.overbilled), f.clause_id, f.quote)
                for f in reply.findings
            ]
            total = _amount(reply.total_overbilled)
            return Answer(reply.decision, findings, total, meter.spent_usd)
        except OUTAGES as error:
            raise ProviderDown(type(error).__name__, meter.spent_usd) from error
        except psycopg.OperationalError:
            raise
        except BudgetExceeded as error:
            if limit < BUDGET_USD:
                return Answer(Decision.INSUFFICIENT_EVIDENCE, [], Decimal(0), cut_off=True)
            raise CheckFailed(error, meter.spent_usd) from error
        except Exception as error:
            # a paid answer that cannot be graded still counts against the cap
            raise CheckFailed(error, meter.spent_usd) from error

    models = _models(settings, llm.id, [single_prompt.TASK])
    del models["cheap"]
    models["cache"] = pool is not None
    return Variant(llm.id, check, models)


@contextmanager
def open_variant(name: str, split: str, dataset: Dataset, *, use_cache: bool) -> Iterator[Variant]:
    if name == "baseline":
        yield _baseline(dataset)
        return
    if name == "single_prompt" and not use_cache:
        yield _single_prompt(dataset, None)
        return
    pool = db.open_pool(Settings().database_url)
    try:
        if name == "agent":
            require_seeded(pool, dataset.invoices(split))
            yield _agent(pool, use_cache=use_cache)
        else:
            yield _single_prompt(dataset, pool)
    finally:
        pool.close()
