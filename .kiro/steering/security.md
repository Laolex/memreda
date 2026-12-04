# Security

## Data handling

- Retail sales, costs, and supplier terms are confidential business data.
  Treat every tenant's data as private to that tenant.
- **Tenant isolation:** every table has a `tenant_id`. Every repository method
  requires a tenant context. PostgreSQL Row-Level Security is enabled on tenant
  tables as defence in depth. A test verifies that cross-tenant reads return
  nothing.
- Do not store personal data unless a spec requires it. If a source file
  contains customer names, phone numbers, or loyalty IDs, ingestion does not
  map them to canonical fields. The original file is still retained
  byte-for-byte (I-D1), so retention and access rules for source files must
  account for this. This is an open decision; see the ingestion design.
- Nigeria Data Protection Act 2023 obligations apply to any personal data.
  A legal review is required before storing personal data.

## Input handling (trust boundary: uploads and API)

- Uploaded files are untrusted. Enforce a maximum size, an allowed media type,
  and an allowed encoding. Parse with streaming readers. Never execute content.
- Resource limits apply per file: bytes, data rows, columns, cell length and
  blank lines. Any untrusted number or date must produce a validation code,
  never an unhandled exception (I-D17).
- Spreadsheet formula injection: values starting with `=`, `+`, `-`, `@`, tab,
  or carriage return are stored as raw text. They are escaped when exported
  back to CSV or XLSX.
- Validate all API input with Pydantic models (`extra="forbid"`).
- Use parameterized queries only. Never build SQL with string formatting from
  user input.
- File names supplied by users are metadata only. Storage keys are derived from
  the content hash and generated IDs.

## Authentication and authorization

- Every API route requires authentication except health checks. The identity
  provider is not decided yet (Amazon Cognito is a candidate). Until it is,
  production rejects every request to a protected route with 401.
- **Development authentication** (`MEMREDA_DEV_AUTH_ENABLED`): HMAC-SHA256
  signed tokens (`Authorization: Dev <token>`) with explicit `sub`,
  `tenant_id`, `kind`, `roles`, and `exp`. The secret
  (`MEMREDA_DEV_AUTH_SECRET`, at least 32 characters) comes from the
  environment. Settings validation refuses to start when it is enabled with
  `MEMREDA_ENV=prod`, and the authenticator refuses construction outside
  `dev`/`test`. Mint tokens with `python -m memreda.devtoken`.
- **Demo access** (`MEMREDA_DEMO_ACCESS_ENABLED`, public demonstration only; see
  `docs/deploy-demo.md`): the documented exception to "every route requires
  authentication". `GET /api/v1/demo-access` and `POST /api/v1/demo-access/session`
  are unauthenticated. The session route exchanges a shared password for a
  `Demo` token signed with its own secret, pinned to one tenant whose
  `data_origin` is `demonstration`, with roles `analyst` and `viewer` only.
  Failed attempts are rate-limited. Settings validation refuses to start with
  both demo access and development authentication enabled.
- Roles (initial): `viewer`, `analyst` (upload, map, commit), `approver`
  (approve or reject recommendations), and `admin`.
- Approval actions require the `approver` role and record the user's identity
  in the ledger. Service accounts cannot hold `approver`.

## Database privileges

- The application role has least privilege. It has no DDL at runtime;
  migrations run under a separate role, and `migrations/env.py` refuses to run
  as any role other than the non-superuser database owner.
- Default privileges give the application role `SELECT` on new tables and
  `USAGE, SELECT` on new sequences in module schemas. Write privileges are
  granted per table in migrations (ADR 0002).
- Row-Level Security policies key on the transaction-local setting
  `app.tenant_id`, set by the unit of work. Unset means no rows.
- On the `ledger` schema the application role has INSERT and SELECT only.
- The raw rows and source files tables are insert-only for the application role.
- The filesystem object store (development and tests) keeps its root,
  `.staging` and per-tenant directories at mode 0700, owned by the running
  user, and objects at 0400, regardless of the process umask. Symlinked
  directories are refused. Objects are published with an atomic hard link and
  never replaced; the directory is fsynced afterwards. These are accident
  guards, not immutability: anyone who can write to the volume can change a
  file. Integrity is therefore verified by re-hashing before use (I-D1).

## Secrets and configuration

- Secrets come from environment variables locally and from AWS Secrets Manager
  in deployed environments. Never commit secrets. `.env` is gitignored and
  `.env.example` contains placeholders only.
- Never log secrets, tokens, raw file contents, or full rows. Logs may contain
  IDs, counts, and hashes.

## Advisory boundary

- No outbound integration may submit orders. Any new outbound network
  integration needs a security review and an entry in this file.

## Supply chain

- Pin dependencies with lockfiles (`uv.lock`, `pnpm-lock.yaml`).
- Do not add a dependency without stating why it is needed. Prefer
  well-maintained libraries.
- Do not copy code from other repositories into this project.

## Development sign-in (task 04)

The web app signs in by pasting a development token, accepted only when
`MEMREDA_ENV` is dev or test. The token is kept in `sessionStorage`. This is
not a production mechanism; no identity provider is chosen.

## Forecasting and evaluation (task 05 spec)

- Tables in `forecasting` and `evaluation` carry `tenant_id` with RLS. The application
  role has INSERT and SELECT only (forecast rows are immutable, I-F6).
- Creating runs, backtests, and scores needs `analyst` or `admin`. Service accounts may
  create runs; they still cannot approve anything.
- Request models use `extra="forbid"`. Logs hold ids, counts, and hashes, not
  per-series quantities.
- No outbound network call from these modules. Forecast data is advisory input only.
