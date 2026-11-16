# ADR 0001: Application layer and the transactional approval boundary

- Status: Accepted
- Date: 2026-11-16
- Related: product.md (human approval), mathematical-invariants.md I-L1, I-L3, I-L4, I-L5

## Context

A human decision on a recommendation and the ledger entry that records it
must be written atomically: a decision without its ledger entry breaks
auditability, and a ledger entry without a decision records something that
did not happen.

The original architecture placed `ledger` below `recommendation` in the
dependency diagram, which as written let `ledger` import `recommendation`
but not the reverse. Either direction couples the two modules: the ledger
should stay a generic append-only record, and recommendations should not
know how decisions are recorded.

## Decision

### 1. An application layer coordinates modules

New package `memreda.application` holds use cases. It depends only on module
public APIs (`memreda.<module>.api`) and the pure parts of `memreda.core`
(`clock`, `errors`, `identity`, `decimal`). It does not import FastAPI,
SQLAlchemy, drivers, or adapters (import-linter contract
`application-purity`).

Layers, top to bottom (contract `module-layers`):

```
memreda.app                     composition root: wires adapters, builds the FastAPI app
memreda.web | health | devtoken HTTP adapters (call use cases)
memreda.application             use cases, unit-of-work protocol
memreda.recommendation | ledger independent siblings (contract recommendation-ledger-independent)
memreda.optimization
memreda.simulation | evaluation
memreda.forecasting
memreda.ingestion
memreda.catalog
memreda.core
```

`recommendation` and `ledger` may no longer import each other in either
direction. This removes the old allowance for `ledger → recommendation`; it
does not loosen any rule.

### 2. Unit of work

`application.unit_of_work.UnitOfWork[P]` is a protocol with one method,
`transaction(tenant_id) -> ContextManager[P]`. `P` is a small dataclass of
ports (here `DecisionPorts(recommendations, ledger)`).

The SQL implementation `core.unit_of_work.SqlUnitOfWork`:

- opens one connection, `BEGIN` (READ COMMITTED);
- sets transaction-local `app.tenant_id` (for Row-Level Security),
  `lock_timeout`, `statement_timeout`, and `TimeZone = UTC`;
- builds every port on that same connection (the `bind` function, supplied by
  the composition root);
- `COMMIT` on normal exit, `ROLLBACK` on any exception.

Error mapping (nothing is retried automatically):

| Failure | Error | HTTP |
|---|---|---|
| Domain rule violated inside the block | the `DomainError` itself, after rollback | its status |
| SQLSTATE 40001, 40P01, 55P03, 23505 | `TransactionConflict` (`retryable: true`) | 409 |
| Connection failure (class 08, invalidated connection) | `TransactionFailed("database_unavailable")` (`retryable: true`) | 503 |
| Any other database error | `TransactionFailed("transaction_failed")` | 500 |
| Any other exception | propagates after rollback, rendered as `internal_error` | 500 |

Database messages are never returned to clients.

### 3. The approval transaction

Use case `DecideOnRecommendationHandler` (`application/decisions.py`),
reached through `POST /api/v1/recommendations/{id}/decisions` with an
`Idempotency-Key` header.

| # | Step | Mechanism |
|---|---|---|
| 1 | Authenticate | Done at the edge (`core.auth.current_actor`). There is no anonymous `Actor`; a missing or invalid credential is 401 before the use case runs. |
| 1b | Authorize | `ensure_human_approver`: `actor.kind == human` and role `approver`. Checked **before** any database access. `admin` does not imply `approver`. |
| 2 | Load + lock | `get_for_update` (`SELECT … FOR UPDATE`, tenant-filtered and RLS-scoped). Unknown or other-tenant ID gives 404. |
| 3 | Idempotency | Look up the decision by `(tenant_id, idempotency_key)`. If found and the request fingerprint matches, return the stored decision and ledger entry with `replayed = true` and write nothing (HTTP 200). If the fingerprint differs, 422 `idempotency_key_reused`. |
| 4 | Eligibility + version | Pure `recommendation.domain.approval.decide`: state must be `proposed` (409 `recommendation_not_pending`), not expired (409 `recommendation_expired`), and `version == expected_version` (409 `stale_recommendation_version`). |
| 5 | Record decision | Insert into `recommendation.decision` (insert-only) and `UPDATE … SET state, version = version + 1 WHERE version = :expected AND state = 'proposed'`. Zero rows gives `TransactionConflict`. |
| 6 | Append ledger entry | `ledger.append`: per-tenant advisory lock, read chain head, compute hash, insert into `ledger.entry` (insert-only). |
| 7 | Commit | Leaving the `with` block. Any failure in 2–7 rolls back both writes. |

Why idempotency is checked before eligibility (the assignment listed it
later): a retry of a request that already succeeded finds the recommendation
in `approved`, so an eligibility check first would turn a safe retry into a
409. Locking the row first means concurrent retries serialize, and the second
one sees the first's committed decision.

The request fingerprint is SHA-256 of canonical JSON of
`{recommendation_id, action, expected_version, reason, actor_subject}`.
Including the actor means another user cannot replay someone else's key.

Concurrency guarantees, tested against PostgreSQL:
- N concurrent deciders on one recommendation: exactly one decision; the
  others get `recommendation_not_pending`.
- N concurrent retries with one key: one write, N−1 replays.
- N concurrent decisions on different recommendations of one tenant: ledger
  sequences 1..N with a valid chain.
- A held row lock beyond `lock_timeout` gives a retryable 409 and no writes.

Database-level backstops: `UNIQUE (recommendation_id)` and
`UNIQUE (tenant_id, idempotency_key)` on decisions;
`CHECK (actor_kind = 'human')`; ledger primary key `(tenant_id, sequence)`;
append-only triggers (ADR 0002).

### 4. Ledger hash envelope (clarifies I-L4)

`entry_hash = SHA-256(prev_hash ‖ canonical_json(envelope))`, where `‖` is
concatenation of the 64-char lowercase hex `prev_hash` (ASCII) and the UTF-8
canonical JSON, and the envelope is
`{payload, payload_type, recorded_at (UTC, microseconds), sequence, subject_id, tenant_id}`.

I-L4 said "canonical_json(payload)". Hashing only the payload would leave an
entry's type, position, time, subject and tenant unprotected. The payload is
stored as its exact canonical text (not `jsonb`, which re-serializes), and
floats are rejected so serialization is stable. Genesis `prev_hash` is 64
zeros. Chains are per tenant.

### 5. Ledger payload for a decision (`recommendation.decision.v1`)

`decision_id, recommendation_id, recommendation_version,
recommendation_content_sha256, action, resulting_state,
actor {subject, kind, auth_method}, reason, decided_at, idempotency_key`.

The recommendation's `content_sha256` is the hook for I-L5: the future
recommendation document will contain the batch IDs, knowledge cutoff, config
hashes, code version and seeds needed for replay.

## Consequences

- Cross-module transactions have one obvious home, and modules stay
  independently testable (an in-memory unit of work exercises the use case
  without a database).
- Each use case defines a ports dataclass and a `bind` function in the
  composition root. This is a small amount of wiring per use case.
- Synchronous request handling holds a pooled connection for the duration
  of the transaction. Acceptable at current scale; revisit with measurements.

## Not decided here

- `modify_and_approve` (needs order quantities), expiry transitions
  (`expired` is never written yet), and recommendation generation.
- Ledger replay and chain verification endpoints, and external anchoring of
  chain heads.
- Production identity provider (D-7).
