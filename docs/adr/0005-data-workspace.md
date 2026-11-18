# ADR 0005: Data Workspace web application

Status: accepted (task 04)

## Context
Catalog and ingestion existed only as an API. Task 04 needs a usable app for
import, review, quality inspection and history, without presenting missing
data as zero and without mock data posing as persisted data.

## Decisions
1. **Frontend**: React 19, TypeScript strict (pinned ~5.9: typescript-eslint
   and openapi-typescript do not yet support TS 7), Vite, React Router,
   TanStack Query. Static build; Vite dev server proxies `/api` (no CORS).
2. **Generated API types**: `pnpm gen:api` produces `src/api/schema.d.ts` from
   the backend OpenAPI document, so the client cannot drift from the server.
3. **Sign-in**: paste a development token (dev/test only, labelled). The token
   is verified against `/me` before it is stored in `sessionStorage`. No
   production identity provider exists (open decision).
4. **Demonstration data**: migration 0005 adds `core.tenant.data_origin`
   (`live|demonstration`) and `ingestion.import_batch.origin`
   (`upload|seed`). A trigger allows `seed` only inside a demonstration
   tenant and freezes `origin`. The UI shows a persistent origin banner and
   "Demo (seeded)" badges. Invariants I-D18 and I-D19.
5. **Seeder**: `python -m memreda.admin seed-demo` creates a demonstration
   tenant through the normal ingestion pipeline (5 batches). Ids are
   deterministic; it is idempotent; an incomplete earlier seed is abandoned
   under a new attempt id because tenants cannot be deleted.
6. **Quality accounting** never turns unknown into zero (I-D18): days are
   `observed`, `observed_zero` (explicit zero row or coverage claim) or
   `missing`.
7. **Read models** are separate endpoints (see `docs/api-v1.md`), tenant
   scoped, with an opaque cursor for batch lists.
8. **Testing**: Vitest with a stubbed `fetch` for page logic (test doubles,
   not persisted data); Playwright against the real backend and the
   `memreda_test` database, a fresh live tenant per run plus a seeded
   demonstration tenant.

## Consequences and limitations
- Catalog remains insert-only; the UI can create a store, a mapping profile
  (JSON) and an alias for an unresolved product value. No other editing.
- E2E and backend pytest share `memreda_test` and must not run together.
- Ingestion stays synchronous (10,000 rows, 10 MiB).
- Data-quality window is at most 366 days and 500 products.
- `as_of` must be strictly earlier than now.
- Dev DB may contain an incomplete demonstration tenant from an earlier seed
  attempt; it is labelled demonstration and harmless.
