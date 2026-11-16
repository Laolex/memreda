# Memreda

Retail decision-intelligence for independent and mid-sized grocery/FMCG
retailers. Advisory only: Memreda never places orders.

Project guidance lives in `.kiro/steering/`; feature specs in `.kiro/specs/`.

## Status

Foundation and application kernel: settings, health endpoints, problem+json
errors, development authentication, unit of work, and the transactional
approval boundary (a human decision and its hash-chained ledger entry commit
together; see `docs/adr/0001-transactional-approval.md`). Recommendation
generation, forecasting, optimization and ingestion are not implemented yet.

## Prerequisites

Python 3.12, [uv](https://docs.astral.sh/uv/), Docker with Compose, GNU Make.

## Quick start

```bash
make install      # create backend/.venv from backend/uv.lock
make env          # create .env with random local passwords (gitignored)
make db-up        # PostgreSQL 16 on 127.0.0.1:55432, waits until healthy
make db-migrate   # apply migrations as the migrator role
make verify       # lint + import contracts + mypy --strict + all tests
make run          # API on http://127.0.0.1:8000 (/healthz, /readyz)
```

Development authentication (dev/test only): set `MEMREDA_DEV_AUTH_ENABLED=true`
in `.env`, then mint a token with
`cd backend && uv run --env-file ../.env python -m memreda.devtoken --sub you@example.test --tenant <uuid> --role approver`.
Production refuses to start with development authentication enabled.

`make help` lists all targets. Pass pytest arguments with `K` (for `-k`) and
`ARGS`, for example `make test-unit K="config"` or `make test ARGS="-x -vv"`.

## Database roles

The container's init script (`docker/postgres/initdb/`) creates two
non-superuser roles on first start:

- `memreda_migrator` owns the databases and runs migrations.
- `memreda_app` is the runtime role. It can connect and use schemas, but
  cannot run DDL. Table privileges are granted per table by migrations.

Integration tests use the separate `memreda_test` database. The init script
runs only when the data volume is new; `docker compose down -v` deletes the
volume and all local data.
