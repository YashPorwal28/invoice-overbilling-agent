# Built from the repository root: the image carries the dataset and the price list.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY backend/src src
RUN uv sync --frozen --no-dev --no-cache

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 app && mkdir -p /app/var/uploads && chown app /app/var/uploads
# the same layout as the repository, so the settings find data, config and evals
WORKDIR /app
COPY --from=build /app/backend backend
COPY config config
COPY data/v1 data/v1
ENV PATH=/app/backend/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER app
EXPOSE 8101
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --start-interval=2s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8101/health', timeout=4)"]
CMD ["uvicorn", "overbilling.api.app:app", "--host", "0.0.0.0", "--port", "8101"]
