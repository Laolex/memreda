# ADR 0002: Database roles, privileges and tenant isolation

- Status: Accepted
- Date: 2026-11-16
- Related: security.md, mathematical-invariants.md I-L3

## Audit of the foundation state (commit 27f92d6)

| Check | Result |
|---|---|
| `memreda_app` superuser / createdb / createrole / bypassrls | all false |
| `memreda_app` role memberships | none; `NOINHERIT` |
| `memreda_app` on databases | `CONNECT` only (no `CREATE`, no `TEMP`) |
| `memreda_app` on module schemas | `USAGE` only |
| Default privileges | **none configured** (gap) |
| Row-Level Security | **not configured** (no tenant tables yet) |
| Migrations run as | `memreda_migrator` by convention only (gap: not enforced) |

## Decision

Roles:
- `memreda_migrator`: owns the databases and every schema object; runs DDL.
  Not a superuser. Created by the container init script locally.
- `memreda_app`: runtime role. No ownership, no membership in other roles.

Migrations (`migrations/env.py`) refuse to run unless connected as the
configured migrator, which must own the database and must not be a
superuser.

Default privileges (migration 0002), set for objects the migrator creates in
`core`, `catalog`, `ingestion`, `recommendation`, `ledger`:

| Object | Default for `memreda_app` |
|---|---|
| Tables | `SELECT` |
| Sequences | `USAGE, SELECT` |

Write privileges are never defaulted. Each migration grants exactly the
writes a table needs, so an insert-only table cannot silently receive
`UPDATE` or `DELETE`. A forgotten grant fails closed (tests fail with
`InsufficientPrivilege`) instead of open. Every new module schema must repeat
the default-privilege statements in the migration that creates it.

Current grants:

| Table | `memreda_app` | Notes |
|---|---|---|
| `recommendation.recommendation` | SELECT, INSERT, UPDATE | state transitions; no DELETE |
| `recommendation.decision` | SELECT, INSERT | append-only trigger |
| `ledger.entry` | SELECT, INSERT | append-only trigger (I-L3) |

Append-only enforcement is layered: missing privileges stop the app role,
and the `core.reject_mutation()` trigger rejects `UPDATE`, `DELETE` and
`TRUNCATE` for every role, including the owner. A superuser can still drop
the trigger; that is outside what the database alone can prevent and is why
the ledger is hash-chained.

Row-Level Security on every tenant table:
`USING / WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)`.
The unit of work sets `app.tenant_id` transaction-locally. With no setting,
no rows are visible or writable. The owner (migrator) is not subject to RLS
(no `FORCE ROW LEVEL SECURITY`), which keeps migrations and data repair
possible; the app role never owns tables.

## Consequences

- Deployed environments need an equivalent of the init script: create both
  roles, make the migrator the database owner, grant `CONNECT` to the app
  role, and revoke `PUBLIC` access. On RDS the master user must not be used
  for migrations.
- Repositories still filter by `tenant_id` explicitly; RLS is defence in depth.
