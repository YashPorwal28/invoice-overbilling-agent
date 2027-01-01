"""Starting, continuing and reviewing runs, and checking one file for the evals."""

import logging
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from dotenv import dotenv_values
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from overbilling.llm import embeddings, make_llm
from overbilling.llm.meter import BUDGET_USD, Meter, Step, UnknownModel, elapsed_ms
from overbilling.models import Assessment, Decision, Invoice, Rule
from overbilling.pipeline import graph, reviews
from overbilling.pipeline.nodes import RULES, BadPdf, Context, State
from overbilling.pipeline.reviews import Review
from overbilling.pipeline.tracing import Tracer, audit
from overbilling.settings import ROOT, Settings

log = logging.getLogger(__name__)

MAX_RESUMES = 3


class NotFound(LookupError):
    """No such invoice or run. Its own type so that a stray KeyError is not taken for one."""


class GaveUp(Exception):
    pass


class ProviderChanged(Exception):
    pass


class RunInProgress(Exception):
    pass


class NotAwaitingReview(Exception):
    pass


class ReviewConflict(Exception):
    pass


@dataclass(frozen=True)
class CheckResult:
    invoice: Invoice | None
    assessment: Assessment
    decision: Decision
    rules: list[Rule]
    retrieved_clause_ids: list[str]
    trace: list[Step]
    cost_usd: Decimal
    latency_ms: int
    # a model call was not made because the budget would not cover it
    budget_refused: bool = False


def _context(
    pool: ConnectionPool,
    run_id: UUID | None = None,
    *,
    use_cache: bool = True,
    budget_usd: Decimal | None = None,
    check_only: bool = False,
    steps: list[Step] | None = None,
) -> Context:
    settings = Settings()
    if settings.provider == "openai":
        # LangSmith reads the environment, which .env does not reach
        for name, value in dotenv_values(ROOT / ".env").items():
            if name.startswith("LANGSMITH_") and value:
                os.environ.setdefault(name, value)
    tracer = Tracer(pool, run_id, steps)
    spent_usd, spent_tokens = Decimal(0), 0
    if run_id:
        # a continued run keeps what it has already spent
        with pool.connection() as conn:
            row = conn.execute(
                "SELECT coalesce(sum(cost_usd), 0), coalesce(sum(input_tokens + output_tokens), 0)"
                " FROM trace_steps WHERE run_id = %s",
                (run_id,),
            ).fetchone()
        assert row
        spent_usd, spent_tokens = row[0], int(row[1])
    meter = Meter(
        make_llm(settings),
        embeddings.embedding_model(),
        tracer,
        pool=pool if use_cache else None,
        budget_usd=BUDGET_USD if budget_usd is None else budget_usd,
        spent_usd=spent_usd,
        spent_tokens=spent_tokens,
    )
    return Context(pool, meter, tracer, settings, check_only)


def _config(run_id: UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


def _url(pool: ConnectionPool) -> str:
    """For connections that must stay outside the pool."""
    assert isinstance(pool.conninfo, str)
    return pool.conninfo


@contextmanager
def _checkpointer(pool: ConnectionPool) -> Iterator[PostgresSaver]:
    with psycopg.connect(
        _url(pool), autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as conn:
        saver = PostgresSaver(conn)
        _set_up(conn, saver)
        yield saver


def _set_up(conn: psycopg.Connection[Any], saver: PostgresSaver) -> None:
    """Creates the checkpoint tables once, however many processes arrive together."""
    table = conn.execute("SELECT to_regclass('public.checkpoint_migrations') AS t").fetchone()
    if table and table["t"]:
        row = conn.execute("SELECT max(v) AS v FROM checkpoint_migrations").fetchone()
        if row and row["v"] == len(saver.MIGRATIONS) - 1:
            return
    # Polled, not waited for: index builds wait for open statements, a blocked lock request too.
    lock = "SELECT pg_try_advisory_lock(hashtext('overbilling.checkpoints')) AS held"
    while not (held := conn.execute(lock).fetchone()) or not held["held"]:
        time.sleep(0.05)
    try:
        saver.setup()
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtext('overbilling.checkpoints'))")


@contextmanager
def _run_lock(pool: ConnectionPool, run_id: UUID, *, wait: bool) -> Iterator[bool]:
    """One process at a time works on a run. The lock goes when its connection does."""
    # its own connection, so that waiting reviews cannot use up the pool
    with psycopg.connect(_url(pool), autocommit=True) as conn:
        function = "pg_advisory_lock" if wait else "pg_try_advisory_lock"
        row = conn.execute(
            f"SELECT {function}(hashtextextended(%s, 0))".encode(), (str(run_id),)
        ).fetchone()
        assert row
        yield wait or bool(row[0])


def start_run(pool: ConnectionPool, invoice_id: str) -> UUID:
    run_id = uuid.uuid4()
    provider = Settings().provider
    with pool.connection() as conn, conn.transaction():
        found = conn.execute(
            "SELECT 1 FROM invoices WHERE id = %s FOR UPDATE", (invoice_id,)
        ).fetchone()
        if not found:
            raise NotFound(f"No invoice {invoice_id}")
        unapplied = conn.execute(
            "SELECT 1 FROM reviews v JOIN runs r ON r.id = v.run_id"
            " WHERE r.invoice_id = %s AND v.applied_at IS NULL",
            (invoice_id,),
        ).fetchone()
        if unapplied:
            raise RunInProgress(f"{invoice_id} has a review that is still being applied")
        try:
            conn.execute(
                "INSERT INTO runs (id, invoice_id, provider, status)"
                " VALUES (%s, %s, %s, 'running')",
                (run_id, invoice_id, provider),
            )
        except psycopg.errors.UniqueViolation:
            raise RunInProgress(f"{invoice_id} is already being checked") from None
        conn.execute("UPDATE invoices SET status = 'processing' WHERE id = %s", (invoice_id,))
        audit(conn, invoice_id, run_id, "run_started", {"provider": provider})
    return run_id


def execute_run(pool: ConnectionPool, run_id: UUID, *, resumed: bool = False) -> None:
    """Runs to the review interrupt, continuing from a checkpoint if there is one."""
    try:
        with _run_lock(pool, run_id, wait=False) as held:
            if held:
                if resumed:
                    _count_resume(pool, run_id)
                _execute(pool, run_id)
    except NotFound:
        raise
    except Exception as error:
        log.exception("run %s failed", run_id)
        _fail(pool, run_id, error)


def _execute(pool: ConnectionPool, run_id: UUID) -> None:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT r.status, r.invoice_id, i.pdf_path, r.provider FROM runs r"
            " JOIN invoices i ON i.id = r.invoice_id WHERE r.id = %s",
            (run_id,),
        ).fetchone()
    if not row:
        raise NotFound(f"No run {run_id}")
    status, invoice_id, pdf_path, provider = row
    if status != "running":
        return
    # a run must not be finished under a label, or at a cost, it was not started with
    if provider != (current := Settings().provider):
        raise ProviderChanged(
            f"This check was started with the {provider} provider and the current one is "
            f"{current}; start the check again."
        )
    context = _context(pool, run_id)
    with _checkpointer(pool) as saver:
        app = graph.build(saver)
        config = _config(run_id)
        saved = app.get_state(config)
        start: State | None = None
        if not saved.values:
            pdf = context.settings.data_dir / pdf_path
            start = {"pdf": str(pdf), "invoice_id": invoice_id}
        if saved.next != ("review",):
            app.invoke(start, config, context=context, durability="sync")
        state = app.get_state(config).values
    _await_review(pool, run_id, invoice_id, state, context)


def _count_resume(pool: ConnectionPool, run_id: UUID) -> None:
    """Records the attempt first, so that a run which kills the process is not retried forever."""
    with pool.connection() as conn, conn.transaction():
        run = conn.execute("SELECT invoice_id, status FROM runs WHERE id = %s", (run_id,))
        row = run.fetchone()
        if not row or row[1] != "running":
            return
        counted = conn.execute(
            "SELECT count(*) FROM audit_log WHERE run_id = %s AND event = 'run_resumed'",
            (run_id,),
        ).fetchone()
        assert counted
        if counted[0] >= MAX_RESUMES:
            raise GaveUp(f"The check was interrupted {counted[0] + 1} times and was given up.")
        audit(conn, row[0], run_id, "run_resumed", {"attempt": counted[0] + 1})


def _await_review(
    pool: ConnectionPool, run_id: UUID, invoice_id: str, state: dict[str, Any], context: Context
) -> None:
    invoice = state["invoice"]
    assessment, investigation = state["assessment"], state.get("investigation")
    with pool.connection() as conn, conn.transaction():
        updated = conn.execute(
            """
            UPDATE runs SET status = 'awaiting_review', decision = %s, assessment = %s,
                            rules = %s, investigation = %s, dispute_draft = %s
            WHERE id = %s AND status = 'running'
            """,
            (
                state["decision"],
                Jsonb(assessment),
                Jsonb(state.get("rules", [])),
                Jsonb(investigation) if investigation else None,
                state.get("dispute_draft"),
                run_id,
            ),
        )
        if not updated.rowcount:
            return
        conn.execute(
            "UPDATE invoices SET status = 'needs_review', supplier_id = %s, extracted = %s"
            " WHERE id = %s",
            (state.get("supplier_id"), Jsonb(invoice) if invoice else None, invoice_id),
        )
        steps = conn.execute(
            "SELECT DISTINCT model, prompt_version FROM trace_steps"
            " WHERE run_id = %s AND model IS NOT NULL",
            (run_id,),
        ).fetchall()
        cost = conn.execute(
            "SELECT coalesce(sum(cost_usd), 0) FROM trace_steps WHERE run_id = %s", (run_id,)
        ).fetchone()
        assert cost
        audit(
            conn,
            invoice_id,
            run_id,
            "evidence_recorded",
            {
                "provider": context.meter.llm.id,
                "clause_ids": state.get("clause_ids", []),
                "models": sorted({model for model, _ in steps}),
                "prompt_versions": sorted({version for _, version in steps if version}),
                "cost_usd": str(cost[0]),
                "assessment": assessment,
                "corrected_purchase_order": state.get("corrected_order_id"),
            },
        )
        audit(
            conn,
            invoice_id,
            run_id,
            "recommendation",
            {"decision": state["decision"], "overbilled": assessment["overbilled"]},
        )


def _fail(pool: ConnectionPool, run_id: UUID, error: Exception) -> None:
    # other messages can carry request details, so only the type is stored
    message = (
        str(error)
        if isinstance(error, BadPdf | UnknownModel | GaveUp | ProviderChanged)
        else f"The check stopped on an error ({type(error).__name__})."
    )
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "UPDATE runs SET status = 'failed', error = %s, finished_at = now()"
            " WHERE id = %s AND status = 'running' RETURNING invoice_id",
            (message, run_id),
        ).fetchone()
        if row:
            [invoice_id] = row
            conn.execute("UPDATE invoices SET status = 'failed' WHERE id = %s", (invoice_id,))
            audit(conn, invoice_id, run_id, "run_failed", {"error": message})


def submit_review(pool: ConnectionPool, run_id: UUID, idempotency_key: str, review: Review) -> None:
    """Records the review and applies it. Repeating the same request changes nothing."""
    with _run_lock(pool, run_id, wait=True):
        with pool.connection() as conn, conn.transaction():
            # the invoice row is locked so that a re-check cannot start in between
            run = conn.execute(
                "SELECT r.status, r.invoice_id FROM runs r JOIN invoices i ON i.id = r.invoice_id"
                " WHERE r.id = %s FOR UPDATE OF i",
                (run_id,),
            ).fetchone()
            if not run:
                raise NotFound(f"No run {run_id}")
            status, invoice_id = run
            stored = conn.execute(
                "SELECT idempotency_key, action, reviewer, comment, dispute_text, applied_at"
                " FROM reviews WHERE run_id = %s",
                (run_id,),
            ).fetchone()
            if stored:
                sent = (
                    idempotency_key,
                    review.action,
                    review.reviewer,
                    review.comment,
                    review.dispute_text,
                )
                if stored[:5] != sent:
                    raise ReviewConflict("This run already has a different review.")
                if stored[5]:
                    return
            else:
                if status != "awaiting_review" or reviews.latest_run(conn, invoice_id) != run_id:
                    raise NotAwaitingReview("This run is not waiting for a review.")
                conn.execute(
                    "INSERT INTO reviews (run_id, idempotency_key, action, reviewer, comment,"
                    " dispute_text) VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        run_id,
                        idempotency_key,
                        review.action,
                        review.reviewer,
                        review.comment,
                        review.dispute_text,
                    ),
                )
                audit(
                    conn,
                    invoice_id,
                    run_id,
                    "review_received",
                    review.model_dump(mode="json"),
                    review.reviewer,
                )
        _resume(pool, run_id)


def _resume(pool: ConnectionPool, run_id: UUID) -> None:
    """Carries a reviewed run from wherever its checkpoint stands to the end."""
    context = _context(pool, run_id)
    with _checkpointer(pool) as saver:
        app = graph.build(saver)
        config = _config(run_id)
        saved = app.get_state(config)
        if saved.next:
            waiting = any(task.interrupts for task in saved.tasks)
            command: Command[Any] | None = Command(resume=True) if waiting else None
            app.invoke(command, config, context=context, durability="sync")
        else:
            reviews.apply_review(context, run_id)


def recover(pool: ConnectionPool) -> None:
    """Call on startup: continues interrupted runs and applies reviews that were not applied."""
    with pool.connection() as conn:
        running = conn.execute("SELECT id FROM runs WHERE status = 'running'").fetchall()
        unapplied = conn.execute("SELECT run_id FROM reviews WHERE applied_at IS NULL").fetchall()
    for (run_id,) in running:
        execute_run(pool, run_id, resumed=True)
    for (run_id,) in unapplied:
        try:
            with _run_lock(pool, run_id, wait=True):
                _resume(pool, run_id)
        except Exception:
            log.exception("could not apply the review of run %s", run_id)


def check_invoice(
    pool: ConnectionPool,
    pdf: Path,
    *,
    use_cache: bool = True,
    budget_usd: Decimal | None = None,
    steps: list[Step] | None = None,
) -> CheckResult:
    """The pipeline up to the decision, leaving no run, audit or invoice rows.

    Trace steps are added to steps as they happen, so a caller has them if the check fails.
    """
    started = time.monotonic()
    context = _context(
        pool, use_cache=use_cache, budget_usd=budget_usd, check_only=True, steps=steps
    )
    app = graph.build(InMemorySaver())
    state = app.invoke(
        {"pdf": str(pdf), "invoice_id": None},
        {"configurable": {"thread_id": str(uuid.uuid4())}},
        context=context,
    )
    invoice = state["invoice"]
    return CheckResult(
        invoice=Invoice.model_validate(invoice) if invoice else None,
        assessment=Assessment.model_validate(state["assessment"]),
        decision=Decision(state["decision"]),
        rules=RULES.validate_python(state.get("rules", [])),
        retrieved_clause_ids=state.get("clause_ids", []),
        trace=context.tracer.steps,
        cost_usd=sum((step.cost_usd for step in context.tracer.steps), Decimal(0)),
        latency_ms=elapsed_ms(started),
        budget_refused=context.meter.refused,
    )
