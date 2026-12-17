# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:0.11 AS uv

FROM python:3.13-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin extractor \
    && mkdir -p /data \
    && chown extractor /data
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# Recorded readings of the evaluation set: the offline demo answers from them.
COPY evaluation/recordings /app/recordings
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    EXTRACTOR_RECORDINGS_DIR=/app/recordings \
    EXTRACTOR_STORAGE_DIR=/data/files
USER extractor
EXPOSE 8090
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=2)"]
ENTRYPOINT ["python", "-m", "invoice_extractor"]
CMD ["all"]
