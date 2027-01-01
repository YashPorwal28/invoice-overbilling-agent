"""The FastAPI application: startup, health and how errors are worded."""

import json
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from starlette.middleware.trustedhost import TrustedHostMiddleware

from overbilling import db
from overbilling.api.guard import Guard, ResponseHeaders
from overbilling.api.routes import log_crash, router
from overbilling.api.schemas import Health, Provider
from overbilling.demo import NotBreakable
from overbilling.llm import embeddings, make_llm
from overbilling.pipeline import (
    NotAwaitingReview,
    NotFound,
    ReviewConflict,
    RunInProgress,
    recover,
)
from overbilling.settings import Settings

HOSTS = ["localhost", "127.0.0.1", "api"]
RUN_WORKERS = 2


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = db.open_pool(Settings().database_url)
    # two runs, each reading four clauses at once, plus the request handlers
    pool.resize(min_size=2, max_size=16)
    executor = ThreadPoolExecutor(RUN_WORKERS, thread_name_prefix="run")
    app.state.pool, app.state.executor = pool, executor
    executor.submit(recover, pool).add_done_callback(log_crash)
    try:
        yield
    finally:
        # runs not yet started stay "running" and are picked up on the next start
        executor.shutdown(cancel_futures=True)
        pool.close()


def _error(status: int, detail: str) -> JSONResponse:
    # the handler for unexpected errors sits outside the middleware that adds these
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    return JSONResponse({"detail": detail}, status, headers)


def _invalid(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    problems = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"][1:]) or item["loc"][0]
        problems.append(f"{where}: {item['msg'].removeprefix('Value error, ')}")
    return _error(422, "; ".join(problems))


def _add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _invalid)
    for kind, status in [
        (NotFound, 404),
        (RunInProgress, 409),
        (ReviewConflict, 409),
        (NotAwaitingReview, 409),
        (NotBreakable, 409),
    ]:
        app.add_exception_handler(kind, lambda _, error, status=status: _error(status, str(error)))
    app.add_exception_handler(
        psycopg.DataError, lambda *_: _error(422, "The request holds text that cannot be stored.")
    )
    for unavailable in (psycopg.OperationalError, PoolTimeout):
        app.add_exception_handler(
            unavailable, lambda *_: _error(503, "The database is not answering.")
        )
    app.add_exception_handler(Exception, lambda *_: _error(500, "The service hit an error."))


def create_app() -> FastAPI:
    settings = Settings()
    app = FastAPI(
        title="Invoice overbilling checker",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    # the last one added runs first
    app.add_middleware(Guard, token=token)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)
    app.add_middleware(ResponseHeaders)
    _add_error_handlers(app)
    app.include_router(router)

    llm = make_llm(settings)
    provider = Provider(
        id=llm.id,
        label=llm.label,
        cheap_model=llm.model("cheap"),
        strong_model=llm.model("strong"),
        embedding_model=embeddings.embedding_model(),
    )

    @app.get("/health")
    def health(request: Request) -> Health:
        try:
            with request.app.state.pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
        except (psycopg.OperationalError, PoolTimeout):
            raise HTTPException(503, "The database is not answering.") from None
        manifest = json.loads((Settings().data_dir / "manifest.json").read_text())
        return Health(status="ok", provider=provider, dataset_version=str(manifest["version"]))

    return app


app = create_app()
