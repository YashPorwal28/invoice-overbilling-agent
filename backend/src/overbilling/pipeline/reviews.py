"""The two steps after the interrupt. The reviews table, not the graph, says what was decided."""

from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import Field, StringConstraints, model_validator

from overbilling.models import Strict
from overbilling.pipeline.nodes import Context, State
from overbilling.pipeline.tracing import audit

ACCEPTED = {"approve": "approved", "dispute": "disputed", "insufficient_evidence": "on_hold"}


class Review(Strict):
    action: Literal["approve", "edit", "reject"]
    reviewer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    comment: str = Field(default="", max_length=2000)
    dispute_text: str | None = Field(default=None, max_length=20_000)

    @model_validator(mode="after")
    def text_goes_with_edit(self) -> "Review":
        if self.action == "edit" and not (self.dispute_text or "").strip():
            raise ValueError("edit needs the dispute text to send")
        if self.action != "edit":
            self.dispute_text = None
        return self


def latest_run(conn: psycopg.Connection, invoice_id: str) -> UUID | None:
    row = conn.execute(
        "SELECT id FROM runs WHERE invoice_id = %s ORDER BY started_at DESC, id LIMIT 1",
        (invoice_id,),
    ).fetchone()
    return row[0] if row else None


def review(state: State) -> dict[str, Any]:
    interrupt("review")
    return {}


def finalise(state: State, *, runtime: Runtime[Context]) -> dict[str, Any]:
    run_id = runtime.context.tracer.run_id
    assert run_id
    apply_review(runtime.context, run_id)
    return {}


def apply_review(context: Context, run_id: UUID) -> None:
    """Sets the outcome in one transaction. A second call finds applied_at set and does nothing."""
    with context.pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """
            UPDATE reviews v SET applied_at = now() FROM runs r
            WHERE v.run_id = %s AND r.id = v.run_id AND v.applied_at IS NULL
            RETURNING v.action, v.reviewer, r.invoice_id, r.decision
            """,
            (run_id,),
        ).fetchone()
        if not row:
            return
        action, reviewer, invoice_id, decision = row
        status = {"approve": ACCEPTED[decision], "edit": "disputed", "reject": "on_hold"}[action]
        # an older run must not overwrite the state of a newer check
        if latest_run(conn, invoice_id) == run_id:
            conn.execute("UPDATE invoices SET status = %s WHERE id = %s", (status, invoice_id))
        conn.execute(
            "UPDATE runs SET status = 'completed', finished_at = now() WHERE id = %s", (run_id,)
        )
        audit(
            conn,
            invoice_id,
            run_id,
            "outcome_applied",
            {"action": action, "decision": decision, "invoice_status": status},
            reviewer,
        )
