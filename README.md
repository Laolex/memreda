# Memreda

Retail decision-intelligence for independent and mid-sized grocery/FMCG
retailers. Advisory only: Memreda never places orders.

Project guidance lives in `.kiro/steering/`; feature specs in `.kiro/specs/`.

## Status

Implemented and tested:

- Application kernel: settings, health endpoints, problem+json errors,
  development authentication, unit of work, row-level tenant isolation.
- Transactional approval boundary: a human decision and its hash-chained
  ledger entry commit together (ADR 0001).
- Catalog: tenants, stores, products, unit conversions, aliases, suppliers
  and supplier terms (ADR 0003).
- CSV ingestion of daily sales, receipt lines and inventory snapshots, with
  validation codes, quality profiles, coverage claims, retraction, and
  as-of daily sales that separate observed, zero and missing (ADR 0004).

- Data Workspace web app (ADR 0005): Command Center, Catalog, Data Import,
  Data Quality and History pages over the catalog and ingestion APIs, with a
  labelled demonstration tenant. Development-token sign-in only.
- ORACLE forecast preview, first slice (`.kiro/specs/oracle-forecasting/`, ADR 0006-0008):
  `POST /api/v1/forecast-previews` computes baseline forecasts (seasonal naive, historical
  mean, naive) as nine-quantile distributions for up to 20 products, with a class A
  rolling-origin comparison labelled optimistic, and stores nothing. The Forecast page shows
  history (missing days as gaps, stockout days left out), forecast bands, reasons for products
  that cannot be forecast, and provenance hashes. The demo seed includes a 180-day synthetic
  forecasting store. Every forecast carries `params_default_unvalidated`: no accuracy claim is
  made, and none can be until there is identified data. Exposure (when a product was first
  on sale) is taken from all committed history.
- Backtests (API only, nothing stored): `POST /api/v1/backtests` scores the baseline policy
  over up to 26 past origins, either class A (optimistic about knowledge time) or class B
  (each origin replayed with the data recorded by then; refused when the history was loaded
  at once). `POST /api/v1/backtests/exposure-policy-comparison` runs masking and keeping
  pre-exposure zeros side by side. Reports include calibration verdicts and per-slice
  metrics; they are evidence, not accuracy claims.

Not implemented: stored forecasts and backtests, the probabilistic models (`negbin`,
`tsb_empirical`), cumulative multi-day windows, prospective (class C) evaluation, a UI for
backtests,
simulation, optimization, recommendation generation, and catalog editing in the UI beyond
stores, aliases and mapping profiles. Contracts:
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
use needs `cd frontend && pnpm exec playwright install chromium`).

`make help` lists all targets. Pass pytest arguments with `K` (for `-k`) and
`ARGS`, for example `make test-unit K="config"` or `make test ARGS="-x -vv"`.

### Public demonstration
The demo at https://memreda.xyz uses synthetic data only. Sign in with the
judge password from the submission. Deployment, judge access and teardown are
described in [docs/deploy-demo.md](docs/deploy-demo.md).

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
