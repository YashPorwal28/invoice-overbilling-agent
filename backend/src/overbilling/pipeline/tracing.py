"""Trace steps and audit entries."""

import logging
import threading
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from overbilling.llm.meter import Step

log = logging.getLogger(__name__)


class Tracer:
    """Keeps the steps of one run and, for a stored run, writes each one as it happens."""

    def __init__(
        self,
        pool: ConnectionPool | None = None,
        run_id: UUID | None = None,
        steps: list[Step] | None = None,
    ) -> None:
        self.pool = pool if run_id else None
        self.run_id = run_id
        self.steps: list[Step] = [] if steps is None else steps
        self._lock = threading.Lock()

    def __call__(self, step: Step) -> None:
        with self._lock:
            self.steps.append(step)
            if not self.pool:
                return
            with self.pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO trace_steps (run_id, seq, node, model, prompt_version, input_tokens,
                                             output_tokens, cost_usd, latency_ms, status, detail)
                    SELECT %(run)s, coalesce(max(seq), 0) + 1, %(node)s, %(model)s, %(version)s,
                           %(input)s, %(output)s, %(cost)s, %(latency)s, %(status)s, %(detail)s
                    FROM trace_steps WHERE run_id = %(run)s
                    """,
                    {
                        "run": self.run_id,
                        "node": step.node,
                        "model": step.model,
                        "version": step.prompt_version,
                        "input": step.input_tokens,
                        "output": step.output_tokens,
                        "cost": step.cost_usd,
                        "latency": step.latency_ms,
                        "status": step.status,
                        "detail": Jsonb(step.detail),
                    },
                )


def audit(
    conn: psycopg.Connection,
    invoice_id: str,
    run_id: UUID,
    event: str,
    payload: dict[str, Any],
    actor: str = "system",
) -> None:
    conn.execute(
        "INSERT INTO audit_log (invoice_id, run_id, event, actor, payload)"
        " VALUES (%s, %s, %s, %s, %s)",
        (invoice_id, run_id, event, actor, Jsonb(payload)),
    )
