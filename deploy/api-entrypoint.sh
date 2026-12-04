#!/bin/sh
# Start the demonstration API: migrate (as the migrator role), seed the labelled synthetic
# demonstration tenant (idempotent), then serve. The API port is published only on the
# internal Docker network; Caddy is the only client, so its X-Forwarded-For is trusted.
set -eu
cd /app/backend
uv run --no-sync alembic upgrade head
uv run --no-sync python -m memreda.admin seed-demo
# One stored forecast run for the demo forecasting store (idempotent per data date). The demo
# still serves if it cannot be stored, for example when the data ends today.
uv run --no-sync python -m memreda.admin seed-demo-run || echo "seed-demo-run failed; continuing" >&2
exec uv run --no-sync uvicorn memreda.app:create_app --factory \
  --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*' --no-server-header
