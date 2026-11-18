# Implementation Plan: Retail Data Ingestion

Each task is done only when its **Verify** command passes and the listed tests
exist. Tasks depend only on the tasks listed in **Depends on**. Pure-domain
tasks (5–8) need no database and can run in parallel with tasks 3–4.

Prerequisite: the dependencies listed in the assignment report must be approved
before task 1 installs anything.

- [x] 1. Repository scaffolding and toolchain
  - Run `git init`. Add `.gitignore` (including `.env` and `var/`), `.env.example`,
    `docker-compose.yml` (PostgreSQL 16 only), and a `Makefile` with targets
    `db-up`, `db-down`, `lint`, `typecheck`, `test-unit`, `test-property`,
    `test-integration`, `verify`. Test targets accept an optional
    `K=<pytest -k expression>` (for example `make test-unit K="fields or units"`).
  - Add `backend/pyproject.toml` managed by `uv`. Configure ruff, `mypy --strict`,
    pytest markers (`invariant`, `integration`), a Hypothesis CI profile, and
    `import-linter` contracts that encode the module dependency rules in
    `architecture.md`.
  - Add an empty package skeleton for each module, plus one smoke test.
  - **Verify:** `make verify` passes. Also, a deliberately added forbidden import
    (`ingestion` → `forecasting`) makes `lint-imports` fail; remove it afterwards.
  - _Requirements: none (foundation)_
  - **Done.** The violation checks are automated in
    `tests/unit/test_module_boundaries.py` instead of being a manual step.
    The foundation assignment also delivered parts of tasks 2 and 3; those
    parts are marked *(done in foundation)* below.

- [x] 2. Core kernel
  - `Clock` protocol with `SystemClock` and `FixedClock`; aware-UTC guard.
  - `core.decimal`: a Decimal context (prec 38) and `parse_strict_decimal`
    helpers shared by modules.
  - `core.problems`: RFC 9457 model, `DomainError(code, status, detail, extensions)`,
    and a FastAPI exception handler. *(done in foundation, with a correlation-ID
    middleware)*
  - `core.tenancy` and `core.auth`: an `Actor(user_id, tenant_id, roles)`; the
    dev/test signed-header stub, refused at startup unless
    `MEMREDA_ENV ∈ {dev, test}` (D-7); a `require_role` dependency.
  - FastAPI app factory with `/healthz`. *(done in foundation, plus `/readyz`
    for database readiness; `Settings` already refuses
    `MEMREDA_DEV_AUTH_ENABLED=true` when `MEMREDA_ENV=prod`. The stub itself
    is still to do.)*
  - **Tests:** unit tests for FixedClock, the problem serializer, and a role
    check returning 401/403; a test that the stub is refused when
    `MEMREDA_ENV=prod`.
  - **Verify:** `make test-unit`
  - _Requirements: 9.1, F9.1_ · Depends on: 1
  - **Done (implementation task 02).** `core.tenancy` became `core.identity`
    (`Actor`, `Role`, `ActorKind`); `core.auth` holds the authenticators and
    FastAPI dependencies. A framework-free `core.errors` now holds
    `DomainError`. See ADR 0001 and ADR 0002.

- [x] 3. Database foundation
  - Alembic setup. Migration 0001 creates the `core`, `catalog`, and
    `ingestion` schemas. *(done in foundation)*
  - Roles `memreda_migrator` and `memreda_app`. *(done in foundation, but by the
    container init script, not by migration 0001: roles are cluster-wide and
    carry passwords, which must not live in migrations. Deployed environments
    need an equivalent provisioning step; see risks.)*
  - RLS helper: done in implementation task 02. `SqlUnitOfWork` sets
    `app.tenant_id` per transaction, and migration 0002 adds the first RLS
    policies and default privileges (ADR 0002).
  - Still to do: `core.tenant` (and a foreign key from tenant tables to it).
  - Test fixtures: a migrated database per session, and a transaction rollback
    per test. *(done in foundation)*
  - **Tests:** upgrade head → downgrade base → upgrade head on an empty database;
    the app role cannot run DDL. *(done in foundation)*
  - **Verify:** `make db-up && make test-integration`
  - _Requirements: 9.2_ · Depends on: 1

- [x] 4. Minimal catalog
  - Tables per design §5.2 (catalog), with RLS. Repositories, `catalog.api`
    services, the `CatalogSnapshot` DTO (products, aliases by key, conversions),
    and HTTP routes for stores, products, conversions, and aliases.
  - **Tests:** every R1 criterion and failure F1.1–F1.6; a cross-tenant read
    returns 404; alias normalization is used for the uniqueness check.
  - **Verify:** `make test-integration K=catalog`
  - _Requirements: 1.1–1.5, F1.1–F1.6, 9.2_ · Depends on: 2, 3, 6 (for `normalize`)

- [x] 5. Mapping profile domain
  - `MappingProfileSpec` per design §5.1, with cross-field validators (required
    fields per kind, constant XOR source_column, date-format directives,
    separators distinct, `snapshot_time_of_day` rule). Canonical JSON and
    `spec_sha256`.
  - **Tests:** a unit test per F2.1–F2.5. A Hypothesis test that canonical
    JSON is stable under key reordering and that equal specs give equal hashes.
  - **Verify:** `make test-unit K=profile && make test-property K=profile`
  - _Requirements: 2.3, 2.4, F2.1–F2.5_ · Depends on: 2

- [x] 6. Field parsers, normalization, unit conversion (pure)
  - `fields.py` and `units.py` per design §4.3–4.6. `IssueCode` enum (§4.10).
  - **Tests (Hypothesis):** decimal parse/format round trip for every
    `NumberFormat`; scientific notation is rejected; `to_base_qty` is exact,
    and its inverse returns the original (I-D8); negative quantities are rejected
    (I-D9); `normalize` is idempotent; date parsing never accepts a string that
    does not match the format; nonexistent or ambiguous local times are detected
    (using a DST timezone in the test). A unit test checks the `IssueCode` set
    against the codes listed in requirements.md.
  - **Verify:** `make test-unit K="fields or units" && make test-property K="fields or units"`
  - _Requirements: 4.4–4.7, F4.9–F4.12, I-D8, I-D9_ · Depends on: 2

- [x] 7. Decoding and CSV reading (pure)
  - `decoding.py` and `csv_reader.py` per design §4.1–4.2, producing
    `RawRecord(line_number, cells)` or a `FileError`.
  - **Tests:** a Hypothesis round trip (arbitrary cell text including
    delimiters, quotes, newlines, and `₦` → write → read gives identical cells:
    I-D2). Unit tests for F4.1–F4.6, the BOM, `\r` line endings, blank lines,
    and line numbers for multiline quoted cells.
  - **Verify:** `make test-unit K=csv && make test-property K=csv`
  - _Requirements: 4.1, F4.1–F4.7_ · Depends on: 5

- [x] 8. Row validation and canonicalization (pure)
  - `validate_rows(records, profile, catalog_snapshot, store_tz, today,
    active_keys) -> ValidationResult` (candidates, issues, counts,
    `result_sha256`), plus `identity.py`. Covers design §4.5, §4.7, and §4.8,
    including the cross-granularity conflict and F4.17.
  - **Tests (Hypothesis):** `accepted + rejected = total`; candidates map 1:1 to
    accepted rows (I-D4); a duplicate key rejects the whole group; the function
    is deterministic (same input gives the same `result_sha256`). Unit tests for
    every row-level F4.* and W4.* code.
  - **Verify:** `make test-unit K=validation && make test-property K=validation`
  - _Requirements: 4.2, 4.3, 4.8, 4.11, F4.7–F4.17, W4.1–W4.3_ · Depends on: 5, 6, 7

- [x] 9. Source file storage and upload endpoint
  - `ObjectStore` port, a local filesystem adapter under `var/objects`, and
    content-addressed keys. Migrations for `source_file`, `mapping_profile`,
    and `import_batch` (with the partial unique index). Profile create/get
    routes. `POST /import-batches`, which streams with a size cap and hashes
    while streaming.
  - **Tests:** the stored bytes rehash to `content_sha256` (I-D1); identical
    bytes are stored once; a duplicate live batch gives 409 with
    `existing_batch_id` (I-D7); F3.1–F3.4; an injected ObjectStore failure gives
    503 and no batch row (F3.6); profile versioning (R2.1, R2.2, F2.6).
  - **Verify:** `make test-integration K="upload or profile"`
  - _Requirements: R2.1, R2.2, F2.6, R3, F3.1–F3.6_ · Depends on: 4, 5

- [x] 10. Validate endpoint
  - Migrations for `raw_row` and `row_issue`. `ValidateService`: on the first
    run, parse and persist raw rows; on every run, build the catalog snapshot
    and active keys, run `validate_rows`, store issues for run n, and transition
    the state. `GET /import-batches/{id}/issues` with pagination.
  - Measure the duration for a synthetic 500k-row file and record the result in
    a new ADR under `docs/adr/` (decision D-3). Do not claim performance
    without this measurement.
  - **Tests:** R4.1, 4.9, and 4.10 (re-validation after adding an alias
    resolves `unknown_product`); 4.11 (no observations after validation);
    F4.18; a file-level error gives `failed`.
  - **Verify:** `make test-integration K=validate`
  - _Requirements: R4, F4.1–F4.18_ · Depends on: 8, 9

- [x] 11. Commit with coverage
  - Migrations for `sales_observation`, `inventory_snapshot`, and
    `coverage_record`, with insert-only grants. `coverage.py` (pure, design
    §4.9). `CommitService` per design §6.3.
  - **Tests:** R5.1–5.6; F5.1–F5.8; a Hypothesis test of coverage rules
    (F5.5, F5.6); atomicity under an injected failure; two concurrent
    conflicting commits leave exactly one committed (F5.7); observation count
    equals accepted rows (I-D4).
  - **Verify:** `make test-integration K=commit && make test-property K=coverage`
  - _Requirements: R5, F5.1–F5.8, I-D3, I-D4, I-D6_ · Depends on: 10

- [x] 12. Reject and retract
  - The `batch_retraction` table (insert-only). Reject and retract services
    and routes.
  - **Tests:** R6.1–6.4, F6.1–F6.3; re-importing the same file after retraction
    is allowed.
  - **Verify:** `make test-integration K="reject or retract"`
  - _Requirements: R6_ · Depends on: 11

- [x] 13. As-of daily sales reader
  - `daily_sales.py`, a pure fold (observations, coverage, date range) →
    entries. `ObservationReader` SQL implementation using the active-as-of
    predicate (§5.3). `GET /daily-sales`.
  - **Tests (Hypothesis, pure):** each date gets exactly one status;
    `missing` ⇔ no rows and no coverage (I-D5); sums are conserved (I-D10).
    **Integration:** a query at K before commit, between commit and retraction,
    and after retraction (I-D11); the answer for a fixed K is unchanged after a
    later import; F7.1–F7.3.
  - **Verify:** `make test-property K=daily_sales && make test-integration K=daily_sales`
  - _Requirements: R7, F7.1–F7.3_ · Depends on: 12

- [x] 14. Traceability and privilege checks
  - `GET /observations/{id}/trace`.
  - **Tests:** R8.1; the app role's UPDATE and DELETE on each insert-only table
    raise `InsufficientPrivilege` (R8.2, F8.2); RLS returns nothing across
    tenants (R9.2); a log-capture test confirms no cell values appear in logs
    during validation (R9.3).
  - **Verify:** `make test-integration K="trace or privilege or rls or logging"`
  - _Requirements: R8, R9.2–9.4_ · Depends on: 11

- [x] 15. Acceptance suite on synthetic data
  - A generator under `tests/fixtures/synthetic/` that produces labelled
    synthetic CSVs: one clean file per dataset kind, plus one file per failure
    code. An HTTP-level end-to-end test: upload → validate → commit → read →
    retract → read.
  - A meta-test that checks every `@pytest.mark.invariant` ID I-D1 to I-D11 is
    referenced by at least one test.
  - **Verify:** `make verify`
  - _Requirements: all_ · Depends on: 13, 14

- [ ] 16. Frontend scaffold
  - Vite + React + TypeScript (strict) under `frontend/` with ESLint, Vitest,
    Playwright config, and a typed API client generated from the FastAPI
    OpenAPI schema.
  - **Verify:** `pnpm -C frontend typecheck && pnpm -C frontend test --run`
  - _Requirements: none (foundation)_ · Depends on: 1

- [ ] 17. Import UI: upload, review issues, commit
  - Pages for upload, a batch summary, a filterable issues table (row, column,
    raw value, code), and a commit dialog with `accept_partial` and a coverage
    range. The commit dialog shows `coverage_blocked_by_rejections` errors
    verbatim. Status labels distinguish observed, zero, and missing.
  - **Tests:** Vitest tests for the components. A Playwright flow against a
    locally running backend using synthetic fixtures.
  - **Verify:** `pnpm -C frontend test --run && pnpm -C frontend exec playwright test`
  - _Requirements: R3–R6 (UI)_ · Depends on: 15, 16

## Status after implementation task 03 (2026-11-17)

Tasks 1-15 are done and verified by `make verify` (see the commit message for
counts). Tasks 16-17 (frontend) are **not started**.

Where the implementation differs from the task text above:

- Task 3: `core.tenant` and tenant foreign keys landed in migration 0003
  (with the catalog); every tenant table now references `core.tenant` and
  tenant-owned rows are referenced through composite `(tenant_id, id)` keys.
- Task 4: the catalog also includes suppliers and supplier-product terms
  (Stage A of task 03). Catalog rows are insert-only (ADR 0003, C-1).
- Task 9: upload takes a raw request body plus `store_id`/`profile_id`
  query parameters instead of multipart form data, so no `python-multipart`
  dependency was added.
- Task 10: validation stores a `validation_run` row per run with the quality
  profile. The 500k-row measurement was **not** done; a 20k-row measurement
  is recorded in ADR 0004 and D-3 remains open.
- Task 11: commit recomputes the result under an exclusive per-store lock and
  compares it with the reviewed run's `result_sha256`. Coverage is also
  refused when another batch has sales on the claimed dates.
- Task 13: daily-sales entries also report inventory evidence and a
  censoring flag (I-D14).
- Task 15: `tests/unit/test_invariant_coverage.py` checks that every
  implemented invariant is named by a test, and
  `test_every_issue_code_is_exercised_by_some_test` checks every issue code.

Verification commands: `make db-up && make db-migrate && make verify`.

## Status after hardening task 03A (2026-11-18)

Tasks 1-15 remain done; their behaviour was corrected where the independent review
found defects (see ADR 0004, "Hardening decisions"):

- [x] 03A.1 Decimal totality: no untrusted number or date raises (I-D17).
- [x] 03A.2 Blank-line runs are aggregated and bounded; `too_many_blank_lines`.
- [x] 03A.3 Object store: private directories, owner-read-only objects, atomic `link`
  publish, directory fsync; stored bytes re-hashed before use (I-D1).
- [x] 03A.4 `as_of` semantics defined and tested under concurrency (I-D11).
- [x] 03A.5 Injective line ids and hashed encodings (I-D16).
- [x] 03A.6 Synchronous limits lowered to 10,000 rows / 10 MiB from measurements.
- Task 10 note: the earlier line "Measure the duration for a synthetic 500k-row file" was
  not carried out; the measured sizes are 5,000 to 40,000 rows (ADR 0004).
- Tasks 16-17 (frontend) are still not started.

## Status after task 04 (Data Workspace)
Tasks 16-17 (frontend scaffold, import UI) are done as part of task 04, with a
wider scope (five pages). See `docs/adr/0005-data-workspace.md`. Unit tests use
Vitest with a stubbed `fetch` (test doubles only); Playwright covers the
upload, review, commit, history, withdrawal flow against the real backend.
