# Memreda

Memreda turns unreliable retail sales data into explainable probabilistic demand forecasts,
with every number traceable to the source row it came from. It is built for independent
grocery and FMCG shops; the first target market is Nigeria. Memreda is advisory only: it
never places orders.

Specs and project rules: `.kiro/specs/` and `.kiro/steering/`.

## Try the demo

**https://memreda.xyz**: synthetic data only. Sign in with the demo password given in the
submission's testing instructions. A session lasts 8 hours, is limited to the demonstration
tenant, and has analyst rights (it can import files, but can never approve anything).

A five-minute path:

1. **Overview:** tenant counts and recent imports. The "DEMO · SYNTHETIC DATA" strip stays on
   every page.
2. **Data → Data Quality:** each product-day is observed, a true zero or unknown. Unknown days
   are never counted as zero.
3. **Data → Data Import:** open `demo_daily_day31_pending.csv` to see rejected rows with their
   original cells and reasons. You can also upload a small CSV (up to 1 MiB) with a mapping
   profile.
4. **ORACLE:** choose store `DEMO-LAGOS-02`, search `DEMO-FC`, tick a few products and press
   **Compute forecast**. Use "Use the latest data date" if it is offered. Switch products with
   the tabs. Steady sellers get a forecast range. `DEMO-FC-CENSORED`, `-COLD`, `-STALE` and
   `-NODEMAND` are refused, each with its reason. Open **Evidence** under a forecast and click
   a batch to see its source file and hash.
5. **Evaluation:** the class A caveat, and the synthetic benchmark across 10 regimes. Compare
   `smooth` with `closed sundays`.

API: after signing in, `POST /api/v1/forecast-runs` stores a run and
`POST /api/v1/forecast-runs/{id}/verify` re-checks it (`docs/api-v1.md`). To run everything
locally, see [Quick start](#quick-start).

## What works today

Everything below is implemented and covered by `make verify` (1,388 backend tests,
116 frontend tests).

- **Ingestion** of daily sales, receipt lines and stock counts from CSV. Source files are
  kept byte for byte with their SHA-256. Every raw row is kept and every rejected row says
  why. Each product-day is observed, a true zero (only inside a coverage claim) or unknown,
  and unknown is never counted as zero. Re-importing a file creates nothing new. Committed
  batches can be retracted without deleting anything (ADR 0004).
- **ORACLE forecasts** as nine quantiles per product per day, from five models: naive,
  seasonal naive, historical mean, `negbin` (negative binomial, shipped after its derivation
  checks) and `tsb_empirical` (intermittent sellers). Products that cannot be forecast get
  a reason code, never a zero (ADR 0006-0008). The selection rule (`rule_v1`): `negbin` for
  smooth products in a discrete unit, else `historical_mean`; every candidate and why it was or
  was not used is stored with the forecast.
- **Stored forecast runs**: idempotent per client request id, immutable in the database
  (no UPDATE or DELETE for the application role, and a trigger for every role), and
  **verifiable**. `POST /api/v1/forecast-runs/{id}/verify` recomputes a run at its stored
  knowledge time and returns `match`, `match_within_tolerance` or `mismatch` with the first
  differing field.
- **Evaluation**: rolling-origin comparisons on a tenant's own history, labelled evidence
  class A (optimistic), class B replay when history arrived progressively, and a synthetic
  benchmark over ten demand regimes (`docs/reports/oracle-benchmark-synthetic.md`).
- **Approval boundary**: a human decision and its hash-chained ledger entry commit in one
  transaction (ADR 0001).
- **Web app** with five workspaces: Overview, Data (import, quality, catalog), ORACLE,
  Evaluation and Evidence. Every quantity shows whether it is observed, derived or
  estimated, and every forecast shows its uncertainty.
- **Tenant isolation** with PostgreSQL Row-Level Security, least-privilege database roles,
  and 14 import-boundary contracts.

**Not built yet:** inventory simulation, order optimization, recommendation generation,
live (class C) scoring of stored forecasts, and a production identity provider. The
invariants for simulation and optimization are written in
`.kiro/steering/mathematical-invariants.md`; their specs come next. API contracts:
`docs/api-v1.md`, `docs/data-contracts.md`.

Create a tenant before using the API:
`cd backend && uv run --env-file ../.env python -m memreda.admin create-tenant --name "..."`.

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

### Running the web app
```bash
make db-up && make db-migrate
make frontend-install                    # pnpm install --frozen-lockfile
make seed-demo                           # labelled demonstration tenant (idempotent)
make dev-api                             # API with development auth enabled
make dev-ui                              # http://127.0.0.1:5173, proxies /api
```
Sign in by pasting a development token (see above). Frontend checks run in
`make verify`. Browser tests: `make frontend-e2e` (needs `make db-up`, uses
the `memreda_test` database, so do not run it while pytest is running; first
use needs `cd frontend && pnpm exec playwright install chromium`). If another dev server already uses port 5173, run
`MEMREDA_E2E_WEB_PORT=5174 make frontend-e2e`.

`make help` lists all targets. Pass pytest arguments with `K` (for `-k`) and
`ARGS`, for example `make test-unit K="config"` or `make test ARGS="-x -vv"`.

### Deploying the demonstration
Setup, secrets, judge access and teardown are in [docs/deploy-demo.md](docs/deploy-demo.md).

## Database roles

The container's init script (`docker/postgres/initdb/`) creates two
non-superuser roles on first start:

- `memreda_migrator` owns the databases and runs migrations.
- `memreda_app` is the runtime role. It can connect and use schemas, but
  cannot run DDL. Table privileges are granted per table by migrations.

Integration tests use the separate `memreda_test` database. The init script
runs only when the data volume is new; `docker compose down -v` deletes the
volume and all local data.

## License

Memreda is licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
Third-party dependencies keep their own licenses (installed from `backend/uv.lock` and
`frontend/pnpm-lock.yaml`; all permissive).
