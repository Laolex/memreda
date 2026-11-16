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
  provider is not decided yet (Amazon Cognito is a candidate).
- Roles (initial): `viewer`, `analyst` (upload, map, commit), `approver`
  (approve or reject recommendations), and `admin`.
- Approval actions require the `approver` role and record the user's identity
  in the ledger. Service accounts cannot hold `approver`.

## Database privileges

- The application role has least privilege. It has no DDL at runtime;
  migrations run under a separate role.
- On the `ledger` schema the application role has INSERT and SELECT only.
- The raw rows and source files tables are insert-only for the application role.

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
