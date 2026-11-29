# Architecture

## Style: modular monolith

Memreda ships as one deployable backend process plus one static frontend.
Modules are isolated by code boundaries and by database schema, not by network
calls. Do not introduce a separate service unless there is a documented, measured
technical requirement, such as a workload that needs different scaling, a
different runtime, or a different failure domain. Record the reason in an ADR
under `docs/adr/`.

Reasons for this choice:
- The team and the product are early, so one deployable keeps operations,
  debugging, and transactions simple.
- Ingestion commit, approval, and ledger writes need transactional consistency,
  and that is much easier inside one process with one database.
- Strict module boundaries still let us extract a module later. Long-running
  quantitative jobs are the most likely candidate.

## Stack

| Concern | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic v2 |
| Persistence | PostgreSQL 16, SQLAlchemy 2.x Core (no ORM identity map in domain code), Alembic migrations, psycopg 3 |
| Quant | NumPy, pandas, SciPy |
| Forecasting | NumPy and SciPy with in-repo pure models (ADR 0007). No pandas, statsmodels, or StatsForecast in v1; ETS is gated on backtest evidence |
| Optimization | Google OR-Tools |
| Frontend | React, TypeScript (strict), Vite |
| Testing | pytest, Hypothesis, Vitest, Playwright |
| Package mgmt | `uv` (backend), `pnpm` (frontend) |
| Deployment | AWS. Target components are TBD (see risks): likely ECS Fargate, RDS PostgreSQL, S3, Secrets Manager |

## Modules and boundaries

```
                 ┌────────────┐
                 │  catalog   │  stores, products, aliases, units, suppliers
                 └─────▲──────┘
                       │
┌───────────┐   ┌──────┴─────┐   ┌─────────────┐   ┌────────────┐
│ ingestion ├──►│observations│◄──┤ forecasting ├──►│ evaluation │
└───────────┘   │ (read API) │   └──────┬──────┘   └────────────┘
                └────────────┘          │
                                 ┌──────▼──────┐   ┌──────────────┐
                                 │ simulation  ├──►│ optimization │
                                 └─────────────┘   └──────┬───────┘
                                                          │
                                                 ┌────────▼────────┐
                                                 │ recommendation  │ (approval boundary)
                                                 └────────┬────────┘
                                                          │
                                                   ┌──────▼─────┐
                                                   │   ledger   │
                                                   └────────────┘
```

| Module | Owns | Must not |
|---|---|---|
| `core` | Shared kernel: IDs, `Clock`, `Quantity`, `Money`, error types, tenancy context | Contain business rules of any module |
| `catalog` | Stores, products, SKU aliases, units of measure, suppliers, supplier-product terms | Hold observations |
| `ingestion` | Source files, import batches, mapping profiles, raw rows, row issues, canonical observations (sales, inventory snapshots) | Estimate, impute, or forecast anything |
| `forecasting` | Forecast runs, model configs, forecast distributions, pure models | Read data beyond its `as_of` cutoff; write observations; import `ingestion` or `catalog` (the application layer adapts data into a `TrainingSeries`, ADR 0006) |
| `evaluation` | Backtests, metrics, calibration diagnostics, live scores of stored forecasts | Train on data after a forecast origin; write to `forecasting` tables; import `ingestion` or `catalog` |
| `simulation` | Inventory simulation runs and outcome distributions | Mutate forecasts or observations |
| `optimization` | Replenishment problems, constraint sets, solutions | Approve or execute orders |
| `recommendation` | Recommendations, explanations, approval workflow | Approve without a human actor |
| `ledger` | Append-only, hash-chained decision records and replay | UPDATE or DELETE entries |

### Application layer (ADR 0001)

Above the modules sits `memreda.application`: use cases that coordinate
several modules inside one **unit of work** (one database transaction).
`recommendation` and `ledger` never import each other; the approval use case
writes the decision and its ledger entry in the same transaction. Above that,
`memreda.web` holds HTTP adapters for use cases, and `memreda.app` is the
composition root that wires persistence adapters into the application layer.

```
memreda.app → memreda.web → memreda.application → modules → memreda.core
```

The application layer imports module `api.py` files and the pure parts of
`core` only (`clock`, `errors`, `identity`, `decimal`), never frameworks,
database libraries, or adapters.

### Dependency rules

- A module depends only on modules **above it** in the diagram, plus `core`.
  Exception, by ADR 0001: `recommendation` and `ledger` are independent
  siblings; neither imports the other.
- Module `domain/` packages import no FastAPI, Starlette, SQLAlchemy, database
  drivers, Alembic, HTTP clients, settings, or adapter packages, directly or
  indirectly. Pydantic is allowed. `core.clock`, `core.errors`,
  `core.identity`, and `core.decimal` are the pure kernel.
- Cross-module calls go through the target module's public `api.py` (service
  functions and Pydantic DTOs). Importing another module's `domain`,
  `persistence`, or tables is forbidden.
- Each module owns one PostgreSQL schema of the same name. A module does not
  read or write another module's schema directly.
- Catalog and ingestion follow the same pattern as decisions: use cases in
  `application/catalog.py` and `application/ingestion.py`, ports bound per
  transaction, adapters wired in `memreda.app` (ADR 0003, ADR 0004).
- These rules are enforced by `import-linter` contracts (`backend/.importlinter`)
  that run in `make lint`. Tests inject violations to prove each contract works.

### Transactions

- Every write path goes through a unit of work: `transaction(tenant_id)`
  begins, sets the tenant for Row-Level Security, and commits on success or
  rolls back on any exception. Database failures become `TransactionConflict`
  (409, retryable) or `TransactionFailed` (500/503). See ADR 0001.

### Layout inside a module

```
memreda/<module>/
  api.py          # public service interface + DTOs (the only importable surface)
  domain/         # pure types and rules; no I/O, no framework imports
  services/       # use-case orchestration; depends on ports
  persistence/    # SQLAlchemy Core tables + repositories (adapters)
  http/           # FastAPI routers; translate HTTP <-> api.py
```

The `domain/` code must be pure and deterministic. Time, randomness, storage,
and I/O are injected through ports: `Clock`, `RandomSource` (seeded),
`ObjectStore`, and repositories.

## Repository structure (target)

```
memreda/
  .kiro/steering/            # this guidance
  .kiro/specs/<feature>/     # requirements.md, design.md, tasks.md
  backend/
    pyproject.toml
    alembic.ini
    migrations/
    src/memreda/
      app.py                 # FastAPI app factory
      core/ catalog/ ingestion/ forecasting/ evaluation/
      simulation/ optimization/ recommendation/ ledger/
    tests/
      unit/ property/ integration/ acceptance/
      fixtures/synthetic/    # generated, labelled synthetic data only
  frontend/
    package.json  vite.config.ts  src/  tests/  e2e/
  docs/adr/
  docker-compose.yml         # local PostgreSQL only
  Makefile                   # canonical verify commands
```

## Cross-cutting conventions

- **Time:** store all timestamps as `timestamptz` in UTC. A *business date* is
  a `date` in the store's local timezone. Never use naive datetimes. Read time
  only through an injected `Clock`.
- **Bitemporality:** observations carry a valid time (`business_date` /
  `observed_at`) and a knowledge time (`recorded_at`, the commit time of the
  batch that introduced them). Quantitative modules read observations as of a
  knowledge time.
- **Money:** integer minor units (kobo) plus a currency code. Never use floats
  for money.
- **Quantities:** `Decimal` plus a unit of measure. Convert to floats only
  inside numerical kernels, never in storage.
- **IDs:** UUIDs generated by the application.
- **Errors over HTTP:** RFC 9457 `application/problem+json` with a stable
  machine-readable `code`.
- **API versioning:** path prefix `/api/v1`.
- **Reproducibility metadata** is attached to every quantitative run: code
  version (git SHA), dependency lock hash, config hash, input data as-of time
  and batch IDs, and random seed.
- **Determinism:** quantitative code takes an explicit seed. OR-Tools solvers
  run with parameters that make them deterministic (for example a fixed seed
  and a single worker for CP-SAT) when a reproducible result is required.

## Frontend (task 04)

`frontend/` is a React/TypeScript static app that talks only to `/api/v1`.
API types are generated from the backend OpenAPI document. See ADR 0005.

## Forecasting (ORACLE) placement (task 05 spec)

Spec: `.kiro/specs/oracle-forecasting/`. Decisions: ADR 0006 (generation boundary,
persistence, evaluation ownership), ADR 0007 (models and dependencies), ADR 0008
(censoring and backtest knowledge time). The repository keeps routers in
`memreda/web` and use cases in `memreda/application`; ORACLE follows that, not the
per-module `http/` and `services/` folders in the target layout above.

Revision 2: the first deliverable is a stateless preview (`POST /forecast-previews`)
without database tables. numpy and scipy arrive with the probabilistic models, not
with the first slice. Persistence follows (ADR 0006 addendum).
