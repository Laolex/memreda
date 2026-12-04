# Memreda API for the public demonstration (docs/deploy-demo.md). Build context: repository root.
FROM python:3.12-slim-bookworm AS api

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv==0.12.13 \
    && useradd --create-home --uid 10001 memreda

WORKDIR /app/backend
# Dependencies first (cached layer), exactly as locked; no development tools.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/alembic.ini backend/README.md ./
COPY backend/migrations ./migrations
COPY backend/src ./src
RUN uv sync --locked --no-dev \
    && mkdir -p /app/backend/var/objects && chown -R memreda /app/backend/var
COPY deploy/api-entrypoint.sh /usr/local/bin/api-entrypoint
RUN chmod 0755 /usr/local/bin/api-entrypoint

USER memreda
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
ENTRYPOINT ["/usr/local/bin/api-entrypoint"]
