"""Endpoints under /api. Handlers are synchronous and run in the server's thread pool."""

import hashlib
import json
import logging
import uuid
from collections.abc import Iterator
from concurrent.futures import Future
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, File, Header, HTTPException, Path, Query, Request
from fastapi import UploadFile as Upload
from fastapi.responses import FileResponse, Response

from overbilling import demo
from overbilling.api import documents, reads
from overbilling.api.guard import MAX_FILE, TOO_LARGE
from overbilling.api.schemas import (
    AuditEntry,
    Breakable,
    BreakRequest,
    BrokenCopy,
    EvalSummary,
    InvoiceDetail,
    InvoiceList,
    InvoiceRow,
    InvoiceStatus,
    Origin,
    Reviewed,
    Run,
    RunStarted,
    TraceStep,
)
from overbilling.models import Decision, ErrorType
from overbilling.pipeline import Review, execute_run, start_run, submit_review
from overbilling.settings import Settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

IDENTIFIER = r"^[A-Za-z0-9_-]{1,64}$"
InvoiceId = Annotated[str, Path(pattern=IDENTIFIER)]
CACHE = {"Cache-Control": "private, max-age=3600"}


def connection(request: Request) -> Iterator[psycopg.Connection]:
    with request.app.state.pool.connection() as conn:
        yield conn


# scope="function" returns the connection before the response is sent
Db = Annotated[psycopg.Connection, Depends(connection, scope="function")]


def log_crash(future: Future[None]) -> None:
    """For work handed to the executor, which would otherwise keep its error to itself."""
    if not future.cancelled() and (error := future.exception()):
        log.error("background work failed", exc_info=error)


def _execute(request: Request, run_id: UUID) -> None:
    state = request.app.state
    state.executor.submit(execute_run, state.pool, run_id).add_done_callback(log_crash)


@router.get("/invoices")
def invoices(
    conn: Db,
    status: InvoiceStatus | None = None,
    decision: Decision | None = None,
    supplier: Annotated[str | None, Query(pattern=IDENTIFIER)] = None,
    error_type: ErrorType | None = None,
    origin: Origin | None = None,
    q: Annotated[str | None, Query(max_length=100, pattern=r"^[^\x00]*$")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> InvoiceList:
    filters = {
        "decision": decision,
        "supplier": supplier,
        "error_type": error_type,
        "origin": origin,
        "q": q or None,
    }
    return reads.invoice_list(conn, filters, status, limit, offset)


def _check_room(request: Request) -> None:
    limit = Settings().max_stored_copies
    with request.app.state.pool.connection() as conn:
        row = conn.execute("SELECT count(*) FROM invoices WHERE origin <> 'dataset'").fetchone()
    assert row
    if row[0] >= limit:
        raise HTTPException(
            409,
            f"The limit of {limit} stored uploads and test copies is reached."
            " Raise MAX_STORED_COPIES to add more.",
        )


@router.post("/invoices", status_code=201)
def upload(request: Request, file: Annotated[Upload, File()]) -> InvoiceRow:
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(413, TOO_LARGE)
    if not data.startswith(b"%PDF"):
        raise HTTPException(415, "The file is not a PDF.")
    _check_room(request)

    # the client's file name is never used
    invoice_id = f"UPL-{uuid.uuid4().hex[:10]}"
    demo.UPLOADS.mkdir(parents=True, exist_ok=True)
    pdf = demo.UPLOADS / f"{invoice_id}.pdf"
    pdf.write_bytes(data)
    try:
        documents.check_upload(pdf)
    except documents.BadUpload as error:
        pdf.unlink()
        raise HTTPException(422, str(error)) from None
    except documents.Busy as error:
        pdf.unlink()
        raise HTTPException(503, str(error)) from None
    pool = request.app.state.pool
    digest = hashlib.sha256(data).hexdigest()
    with pool.connection() as conn, conn.transaction():
        conn.execute(
            "INSERT INTO invoices (id, origin, pdf_path, sha256) VALUES (%s, 'upload', %s, %s)",
            (invoice_id, str(pdf.resolve()), digest),
        )
        conn.execute(
            "INSERT INTO audit_log (invoice_id, event, actor, payload)"
            " VALUES (%s, 'invoice_uploaded', 'api', %s)",
            (invoice_id, json.dumps({"sha256": digest, "bytes": len(data)})),
        )
    _execute(request, start_run(pool, invoice_id))
    with pool.connection() as conn:
        return reads.invoice_row(conn, invoice_id)


@router.get("/invoices/{invoice_id}")
def invoice(conn: Db, invoice_id: InvoiceId) -> InvoiceDetail:
    return reads.invoice_detail(conn, invoice_id)


@router.get("/invoices/{invoice_id}/pdf", response_class=FileResponse)
def invoice_pdf(conn: Db, invoice_id: InvoiceId) -> FileResponse:
    pdf = Settings().data_dir / reads.pdf_path(conn, invoice_id)
    if not pdf.is_file():
        raise HTTPException(404, "The PDF of this invoice is missing.")
    return FileResponse(
        pdf,
        media_type="application/pdf",
        filename=f"{invoice_id}.pdf",
        content_disposition_type="inline",
        headers=CACHE,
    )


@router.get("/invoices/{invoice_id}/pages/{number}.png", response_class=Response)
def invoice_page(conn: Db, invoice_id: InvoiceId, number: int) -> Response:
    pdf = Settings().data_dir / reads.pdf_path(conn, invoice_id)
    image = documents.page_png(pdf, number) if documents.page_count(pdf) else None
    if image is None:
        raise HTTPException(404, "This invoice has no such page.")
    return Response(image, media_type="image/png", headers=CACHE)


@router.get("/invoices/{invoice_id}/audit")
def audit(conn: Db, invoice_id: InvoiceId) -> list[AuditEntry]:
    return reads.audit_entries(conn, invoice_id)


@router.get("/invoices/{invoice_id}/breakable")
def breakable(conn: Db, invoice_id: InvoiceId) -> Breakable:
    return Breakable(error_types=demo.breakable(conn, invoice_id))


@router.post("/invoices/{invoice_id}/runs", status_code=202)
def new_run(request: Request, invoice_id: InvoiceId) -> RunStarted:
    run_id = start_run(request.app.state.pool, invoice_id)
    _execute(request, run_id)
    return RunStarted(run_id=run_id)


@router.post("/invoices/{invoice_id}/break", status_code=201)
def break_invoice(request: Request, invoice_id: InvoiceId, body: BreakRequest) -> BrokenCopy:
    _check_room(request)
    try:
        copy_id, run_id = demo.break_invoice(request.app.state.pool, invoice_id, body.error_type)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    _execute(request, run_id)
    return BrokenCopy(invoice_id=copy_id, run_id=run_id)


@router.get("/runs/{run_id}")
def run(conn: Db, run_id: UUID) -> Run:
    return reads.run(conn, run_id)


@router.get("/runs/{run_id}/trace")
def trace(conn: Db, run_id: UUID) -> list[TraceStep]:
    return reads.trace(conn, run_id)


@router.post("/runs/{run_id}/review")
def review(
    request: Request,
    run_id: UUID,
    body: Review,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=200)],
) -> Reviewed:
    pool = request.app.state.pool
    submit_review(pool, run_id, idempotency_key, body)
    with pool.connection() as conn:
        stored = reads.run(conn, run_id)
        return Reviewed(run=stored, invoice=reads.invoice_row(conn, stored.invoice_id))


def _reports() -> dict[str, dict[str, Any]]:
    """The reports in the directory, by file name. An id is only ever looked up in here."""
    reports = {}
    for path in (Settings().evals_dir / "reports").glob("*.json"):
        try:
            reports[path.stem] = json.loads(path.read_text()) | {"id": path.stem}
        except (OSError, ValueError, TypeError):
            log.warning("skipping unreadable eval report %s", path.name)
    return reports


@router.get("/evals")
def evals() -> list[EvalSummary]:
    summaries = []
    for name, report in _reports().items():
        try:
            summaries.append(
                EvalSummary.model_validate(
                    report
                    | {
                        "split": report["dataset"]["split"],
                        "n": report["dataset"]["n"],
                        "date": report["created_at"],
                    },
                    extra="ignore",
                )
            )
        except (KeyError, TypeError, ValueError):
            log.warning("skipping incomplete eval report %s", name)
    return sorted(summaries, key=lambda s: (s.date, s.id), reverse=True)


@router.get("/evals/{report_id}")
def eval_report(report_id: str) -> dict[str, Any]:
    report = _reports().get(report_id)
    if report is None:
        raise HTTPException(404, "There is no eval report with that id.")
    return report
