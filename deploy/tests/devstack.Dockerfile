# TEST-ONLY API image for the container integration test (deploy/tests/integration.sh).
# It runs tests/dev_stack.py: the real API, engine and SQLite, scanning only local HTTPS mock
# sites inside this container (fake DNS, a test CA). It is never part of a deployment.
# Build context: the repository root (deploy/tests/devstack.Dockerfile.dockerignore applies).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.12.15@sha256:62f8c047d0a0e9ece6b53fc63df902585a67a47a7f318ddec4a37db586edc8e3 /uv /bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH \
    USERNAME_INTEL_DATABASE=/data/username-intel.db
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project
COPY src ./src
COPY tests ./tests
COPY data ./data
RUN uv sync --frozen && useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data && chown app /data && chmod 700 /data
USER app
HEALTHCHECK --interval=3s --timeout=3s --start-period=10s --retries=20 \
  CMD ["/app/.venv/bin/python", "-c", "import sys, urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/health/ready', timeout=2).status == 200 else 1)"]
