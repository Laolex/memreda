#!/bin/sh
# Start the demonstration API: migrate (as the migrator role), seed the labelled synthetic
# demonstration tenant (idempotent), then serve. The API port is published only on the
# internal Docker network; Caddy is the only client, so its X-Forwarded-For is trusted.
set -eu
cd /app/backend
uv run --no-sync alembic upgrade head
uv run --no-sync python -m memreda.admin seed-demo
exec uv run --no-sync uvicorn memreda.app:create_app --factory \
  --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*' --no-server-header
