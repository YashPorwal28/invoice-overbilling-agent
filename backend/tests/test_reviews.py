import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool
from pydantic import SecretStr, ValidationError

from overbilling.pipeline import (
    NotAwaitingReview,
    NotFound,
    Review,
    ReviewConflict,
    RunInProgress,
    execute_run,
    recover,
    reviews,
    service,
    start_run,
    submit_review,
)
from overbilling.settings import Settings

OVERBILLED = "INV-0023"
CLEAN = "INV-0002"
APPROVE = Review(action="approve", reviewer="ana")


@pytest.fixture(scope="module")
def pool(database_url: str) -> Iterator[ConnectionPool]:
    with ConnectionPool(database_url) as opened:
        yield opened
        remove_copies(opened)


def remove_copies(pool: ConnectionPool) -> None:
    """The test database is shared, so invoices made here go again. The audit log cannot."""
    mine = "SELECT id FROM runs WHERE invoice_id LIKE 'T-%'"
    with pool.connection() as conn:
        for table in ("trace_steps", "reviews"):
            conn.execute(f"DELETE FROM {table} WHERE run_id IN ({mine})".encode())
        conn.execute("DELETE FROM runs WHERE invoice_id LIKE 'T-%'")
        conn.execute("DELETE FROM invoices WHERE id LIKE 'T-%'")


def copy_of(pool: ConnectionPool, source: str) -> str:
    """A new invoice row for a dataset PDF, so that tests do not share statuses."""
    invoice_id = f"T-{uuid.uuid4().hex[:8]}"
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO invoices (id, origin, pdf_path, sha256)"
            " SELECT %s, 'upload', pdf_path, sha256 FROM invoices WHERE id = %s",
            (invoice_id, source),
        )
    return invoice_id


def awaiting(pool: ConnectionPool, source: str = OVERBILLED) -> tuple[str, UUID]:
    invoice_id = copy_of(pool, source)
    run_id = start_run(pool, invoice_id)
    execute_run(pool, run_id)
    return invoice_id, run_id


def one(pool: ConnectionPool, query: str, value: object) -> Any:
    with pool.connection() as conn:
        row = conn.execute(query.encode(), (value,)).fetchone()
    assert row
    return row[0] if len(row) == 1 else row


def status(pool: ConnectionPool, invoice_id: str) -> str:
    return str(one(pool, "SELECT status FROM invoices WHERE id = %s", invoice_id))


def events(pool: ConnectionPool, run_id: UUID) -> list[str]:
    with pool.connection() as conn:
        found = conn.execute(
            "SELECT event FROM audit_log WHERE run_id = %s ORDER BY id", (run_id,)
        ).fetchall()
    return [event for (event,) in found]


APPLIED_ONCE = [
    "run_started",
    "evidence_recorded",
    "recommendation",
    "review_received",
    "outcome_applied",
]


def test_a_run_stops_for_review_and_the_review_is_applied(pool: ConnectionPool) -> None:
    invoice_id, run_id = awaiting(pool)

    run = one(
        pool, "SELECT status, decision, dispute_draft, assessment FROM runs WHERE id = %s", run_id
    )
    assert run[:2] == ("awaiting_review", "dispute")
    assert "Overbilled before tax: USD 84.48" in run[2]
    assert "CON-1008-A1#1.1" in run[2]
    assert run[3]["overbilled"] == "84.48"
    assert status(pool, invoice_id) == "needs_review"
    traced = one(
        pool, "SELECT array_agg(node ORDER BY seq) FROM trace_steps WHERE run_id = %s", run_id
    )
    assert {"ingest", "match", "retrieve", "interpret", "investigate", "draft"} <= set(traced)

    submit_review(pool, run_id, "k1", APPROVE)
    submit_review(pool, run_id, "k1", APPROVE)

    assert status(pool, invoice_id) == "disputed"
    assert one(pool, "SELECT status FROM runs WHERE id = %s", run_id) == "completed"
    assert events(pool, run_id) == APPLIED_ONCE
    for key, review in (("k2", APPROVE), ("k1", Review(action="reject", reviewer="ana"))):
        with pytest.raises(ReviewConflict):
            submit_review(pool, run_id, key, review)


@pytest.mark.parametrize(
    ("source", "review", "outcome"),
    [
        (CLEAN, APPROVE, "approved"),
        (OVERBILLED, Review(action="reject", reviewer="ana"), "on_hold"),
        (CLEAN, Review(action="edit", reviewer="ana", dispute_text="We disagree."), "disputed"),
    ],
)
def test_review_outcomes(pool: ConnectionPool, source: str, review: Review, outcome: str) -> None:
    invoice_id, run_id = awaiting(pool, source)
    submit_review(pool, run_id, "k", review)
    assert status(pool, invoice_id) == outcome


def test_one_review_sent_ten_times_at_once_applies_once(pool: ConnectionPool) -> None:
    _, run_id = awaiting(pool)
    with ThreadPoolExecutor(10) as threads:
        list(threads.map(lambda _: submit_review(pool, run_id, "k", APPROVE), range(10)))
    assert events(pool, run_id) == APPLIED_ONCE


def test_of_two_different_reviews_exactly_one_wins(pool: ConnectionPool) -> None:
    invoice_id, run_id = awaiting(pool)

    def send(action: str) -> str | None:
        review = Review.model_validate({"action": action, "reviewer": action})
        try:
            submit_review(pool, run_id, action, review)
        except ReviewConflict:
            return None
        return action

    with ThreadPoolExecutor(2) as threads:
        [winner] = [a for a in threads.map(send, ["approve", "reject"]) if a]

    assert status(pool, invoice_id) == {"approve": "disputed", "reject": "on_hold"}[winner]
    assert events(pool, run_id) == APPLIED_ONCE


def fail(*args: object, **kwargs: object) -> None:
    raise ConnectionError("gone")


@pytest.mark.parametrize(
    ("where", "name"),
    [(service, "_resume"), (reviews, "audit")],
    ids=["before-the-resume", "inside-finalise"],
)
def test_a_review_interrupted_by_a_crash_is_applied_once_by_recover(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch, where: object, name: str
) -> None:
    invoice_id, run_id = awaiting(pool)
    with monkeypatch.context() as patched:
        patched.setattr(where, name, fail)
        with pytest.raises(ConnectionError):
            submit_review(pool, run_id, "k", APPROVE)
    assert one(pool, "SELECT applied_at FROM reviews WHERE run_id = %s", run_id) is None
    assert status(pool, invoice_id) == "needs_review"

    # a re-check now would race the outcome
    with pytest.raises(RunInProgress):
        start_run(pool, invoice_id)

    recover(pool)
    recover(pool)

    assert status(pool, invoice_id) == "disputed"
    assert events(pool, run_id) == APPLIED_ONCE


KILLED_WHILE_CALCULATING = """
import os, signal, sys, uuid
from overbilling import db
from overbilling.pipeline import execute_run, nodes
nodes.calculate = lambda state, context: os.kill(os.getpid(), signal.SIGKILL)
execute_run(db.open_pool(os.environ["DATABASE_URL"]), uuid.UUID(sys.argv[1]))
"""


def test_recover_continues_a_killed_run_from_its_checkpoint(pool: ConnectionPool) -> None:
    invoice_id = copy_of(pool, OVERBILLED)
    run_id = start_run(pool, invoice_id)
    process = subprocess.run(
        [sys.executable, "-c", KILLED_WHILE_CALCULATING, str(run_id)],
        env=os.environ,
        cwd=Path(__file__).parent,
        capture_output=True,
        timeout=60,
    )
    assert process.returncode == -9, process.stderr
    assert one(pool, "SELECT status FROM runs WHERE id = %s", run_id) == "running"
    with pytest.raises(RunInProgress):
        start_run(pool, invoice_id)

    recover(pool)

    assert one(pool, "SELECT status, decision FROM runs WHERE id = %s", run_id) == (
        "awaiting_review",
        "dispute",
    )
    ingests = "SELECT count(*) FROM trace_steps WHERE run_id = %s AND node = 'ingest'"
    assert one(pool, ingests, run_id) == 1
    assert events(pool, run_id) == [APPLIED_ONCE[0], "run_resumed", *APPLIED_ONCE[1:3]]


def test_an_exception_leaves_a_failed_run_not_a_running_one(
    pool: ConnectionPool, database_url: str
) -> None:
    invoice_id = copy_of(pool, CLEAN)
    with pool.connection() as conn:
        conn.execute("UPDATE invoices SET pdf_path = %s WHERE id = %s", (__file__, invoice_id))
    run_id = start_run(pool, invoice_id)

    execute_run(pool, run_id)

    assert one(pool, "SELECT status, error FROM runs WHERE id = %s", run_id) == (
        "failed",
        "The file could not be read as a PDF.",
    )
    assert status(pool, invoice_id) == "failed"
    with pytest.raises(NotAwaitingReview):
        submit_review(pool, run_id, "k", APPROVE)
    with psycopg.connect(database_url) as conn, pytest.raises(psycopg.errors.RaiseException):
        conn.execute("DELETE FROM audit_log")


def test_a_reviewed_invoice_can_be_checked_again_but_an_older_run_cannot_be_reviewed(
    pool: ConnectionPool,
) -> None:
    invoice_id, first = awaiting(pool, CLEAN)
    second = start_run(pool, invoice_id)
    execute_run(pool, second)
    with pytest.raises(NotAwaitingReview):
        submit_review(pool, first, "k", APPROVE)
    submit_review(pool, second, "k", APPROVE)
    third = start_run(pool, invoice_id)
    assert status(pool, invoice_id) == "processing"
    assert third != second


def test_a_failure_before_the_pipeline_starts_does_not_leave_the_run_running(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id = copy_of(pool, CLEAN)
    run_id = start_run(pool, invoice_id)
    monkeypatch.setattr(service, "_execute", fail)

    execute_run(pool, run_id)

    assert one(pool, "SELECT status FROM runs WHERE id = %s", run_id) == "failed"
    assert status(pool, invoice_id) == "failed"


def test_missing_things_are_reported_as_not_found(pool: ConnectionPool) -> None:
    with pytest.raises(NotFound):
        start_run(pool, "INV-9999")
    with pytest.raises(NotFound):
        execute_run(pool, uuid.uuid4())
    with pytest.raises(NotFound):
        submit_review(pool, uuid.uuid4(), "k", APPROVE)


def test_a_run_that_keeps_dying_is_given_up(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id = copy_of(pool, CLEAN)
    run_id = start_run(pool, invoice_id)
    attempts: list[uuid.UUID] = []
    # returns without finishing, as a killed process leaves the run
    monkeypatch.setattr(service, "_execute", lambda pool, run_id: attempts.append(run_id))

    for _ in range(4):
        recover(pool)

    assert attempts.count(run_id) == 3
    assert one(pool, "SELECT status, error FROM runs WHERE id = %s", run_id) == (
        "failed",
        "The check was interrupted 4 times and was given up.",
    )
    assert status(pool, invoice_id) == "failed"


def test_a_reviewer_needs_more_than_spaces() -> None:
    with pytest.raises(ValidationError, match="reviewer"):
        Review(action="approve", reviewer="   ")
    assert Review(action="approve", reviewer=" Asha ").reviewer == "Asha"


def with_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "Settings", lambda: Settings(openai_api_key=SecretStr("test-key")))


def test_a_run_is_not_continued_with_another_provider(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id = copy_of(pool, CLEAN)
    run_id = start_run(pool, invoice_id)
    with_a_key(monkeypatch)
    # the key is made up, so a call would be an error of another kind
    execute_run(pool, run_id, resumed=True)

    failed, error = one(pool, "SELECT status, error FROM runs WHERE id = %s", run_id)
    assert failed == "failed"
    assert error == (
        "This check was started with the scripted provider and the current one is openai; "
        "start the check again."
    )
    assert status(pool, invoice_id) == "failed"
    assert one(pool, "SELECT count(*) FROM trace_steps WHERE run_id = %s", run_id) == 0


def test_a_stored_review_is_applied_after_the_provider_changes(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id, run_id = awaiting(pool)
    with monkeypatch.context() as patched:
        patched.setattr(service, "_resume", fail)
        with pytest.raises(ConnectionError):
            submit_review(pool, run_id, "k", APPROVE)
    # everywhere, as after a restart; .env is kept out so that nothing is traced elsewhere
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(service, "dotenv_values", lambda path: {})

    recover(pool)

    assert status(pool, invoice_id) == "disputed"
    assert events(pool, run_id) == APPLIED_ONCE


KILLED_WHILE_APPLYING = """
import os, signal, sys, uuid
from overbilling import db
from overbilling.pipeline import Review, reviews, service, submit_review
die = lambda *args, **kwargs: os.kill(os.getpid(), signal.SIGKILL)
if sys.argv[2] == "after-storing":
    service._resume = die
else:
    reviews.audit = die
review = Review(action="approve", reviewer="ana")
submit_review(db.open_pool(os.environ["DATABASE_URL"]), uuid.UUID(sys.argv[1]), "k", review)
"""


@pytest.mark.parametrize("moment", ["after-storing", "inside-finalise"])
def test_a_process_killed_before_applying_a_review_applies_it_once_on_recovery(
    pool: ConnectionPool, moment: str
) -> None:
    invoice_id, run_id = awaiting(pool)
    process = subprocess.run(
        [sys.executable, "-c", KILLED_WHILE_APPLYING, str(run_id), moment],
        env=os.environ,
        cwd=Path(__file__).parent,
        capture_output=True,
        timeout=60,
    )
    assert process.returncode == -9, process.stderr
    assert one(pool, "SELECT applied_at FROM reviews WHERE run_id = %s", run_id) is None
    assert status(pool, invoice_id) == "needs_review"

    recover(pool)
    recover(pool)

    assert status(pool, invoice_id) == "disputed"
    assert events(pool, run_id) == APPLIED_ONCE
