# ADR 0006: Forecast generation boundary, persistence, and evaluation ownership

Status: proposed (task 05 specification; not implemented)

## Context
Forecasts will feed simulation, optimization, and human-approved decisions
(ledger replay, I-L5). They must be reproducible, immutable, and evaluable
without change. The layering in `.importlinter` already lets `forecasting` sit
above `ingestion`, so it could import the ingestion API directly.

## Options
1. `forecasting` imports `ingestion.api` and reads data itself.
2. `forecasting` defines a `TrainingSeries` DTO. The application layer adapts the
   existing daily-sales read into it.
3. Persist samples, or persist only quantiles plus a distribution spec.
4. Store backtest forecasts in `forecasting`, or in `evaluation`.

## Decision
- **Option 2.** The forecasting module has no dependency on ingestion or catalog;
  new import-linter contracts enforce it. Its pure code needs no database for
  tests, and the series type makes a post-origin date unrepresentable (I-F1). The
  application layer already coordinates modules this way (recommendation and ledger).
- **Quantiles plus spec, never samples.** Nine fixed levels (`q9-v1`) as typed
  numeric columns with CHECK constraints (monotone, nonnegative, integer for
  discrete), plus the distribution family and parameters as JSON so CDF and a seeded
  sample can be recomputed. Typed columns freeze the grid; changing it needs a new
  grid id and migration. That cost is accepted for database-enforced I-F2, I-F3,
  I-F9.
- **Immutable forecast tables.** INSERT and SELECT only for the application role, plus
  a mutation-rejecting trigger (the ledger mechanism, migration 0002).
- **Backtests and scores live in `evaluation`**, referencing forecasts by id and
  `output_sha256` with no cross-schema foreign key (module isolation). Evaluation
  has no write port into `forecasting`.
- **One transaction per run, read and write separate.** Reads happen at a fixed
  `as_of` (safe across transactions by I-D11). Computation runs outside any
  transaction. Idempotency by `client_request_id` (product assumption: unreliable
  connectivity).
- **Synchronous generation** with limits to be measured (task 24). Background jobs are
  the next step if measurements demand them.

## Consequences
- An extra adapter and DTO layer; accepted for testability and boundary strength.
- The grid is fixed per schema version.
- Forecast rows grow quickly (D-F8); retention is undecided.
- A forecast run holds no store lock while computing, so ingestion is not blocked.
- Rejected: pure ledger-style single table (no relational constraints), and sample storage
  (millions of numbers per run for no accuracy benefit).

## Addendum, revision 2 (refinement pass)

- **Preview before persistence.** The first deliverable is `POST /forecast-previews`: a
  read-only, deterministic computation with no tables. Provenance is carried by
  per-series `input_sha256`, a config hash, a platform fingerprint, and a
  `content_sha256` over all of them. Because reads use a fixed `as_of` (I-D11) and
  streams are keyed, a preview is recomputable, and a later persisted run of the same
  request carries the same `content_sha256` (I-F22). This moves a usable forecast
  ahead of migrations, repositories, idempotency, and replay without weakening
  immutability: nothing exists to mutate until persistence lands.
- **Completeness and outcomes in the database.** The not-produced-has-no-rows rule
  (I-F21) and the run completeness rule (I-F18) are enforced by a trigger and a deferred
  constraint, in addition to application tests.
- **Rejected:** persisting previews "just in case" (an unindexed pile of rows with
  unclear retention) and a `failed` run state (infrastructure failure writes nothing).
