# FastAPI service image: ONE uvicorn worker (one process per database file), non-root,
# no secrets inside (credentials come from env_file at runtime), read-only root filesystem.
# Build context: the repository root. Base images are pinned by digest (tag kept for
# readability); dependabot proposes digest updates.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.15@sha256:62f8c047d0a0e9ece6b53fc63df902585a67a47a7f318ddec4a37db586edc8e3 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# dependencies first (cached layer), exactly as locked
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown app:app /data && chmod 700 /data
COPY --from=build /app/.venv /app/.venv
COPY data/sites.json /app/data/sites.json
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    USERNAME_INTEL_DATASET=/app/data/sites.json \
    USERNAME_INTEL_DATABASE=/data/username-intel.db \
    USERNAME_INTEL_LOG_FORMAT=json
WORKDIR /app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/health/ready', timeout=2).status == 200 else 1)"]
# umask 077: SQLite's -wal/-shm files are owner-only from the moment they are created.
# --workers 1: never more (rate limits, SSE counters and job control are per process).
# --no-proxy-headers: the API is not browser-facing; it trusts only the TCP peer.
# --no-access-log: the app logs its own access lines without query strings.
CMD ["sh", "-c", "umask 077 && exec uvicorn username_intel.api.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-proxy-headers --no-access-log --no-server-header --timeout-graceful-shutdown 10"]
