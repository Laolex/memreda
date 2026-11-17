# ADR 0003: Tenant root, catalog ownership and referential integrity

- Status: Accepted
- Date: 2026-11-17
- Related: ADR 0002 (privileges, RLS), domain-model.md (Catalog)

## Decision

### Tenant root

`core.tenant (id, name, created_at)` is the root of ownership. Every tenant
table has `tenant_id … REFERENCES core.tenant (id)`, including the tables
created before this ADR (`recommendation.*`, `ledger.entry`, migration 0003).

Tenants are created by an operator command, not an HTTP endpoint:
`python -m memreda.admin create-tenant --name …`. It runs as the application
role; the RLS policy on `core.tenant` (`id = app.tenant_id`) only lets a
transaction insert the tenant it is scoped to. A request from an actor whose
tenant does not exist fails with `409 referenced_entity_missing`.

### Composite foreign keys

Every reference to a tenant-owned row is a composite key
`(tenant_id, <id>) REFERENCES <table> (tenant_id, id)`. A row can therefore
never point at another tenant's store, product, supplier or batch, even if a
bug passed the wrong id. Tested in `tests/integration/test_catalog.py`.

### Catalog entities

| Table | Key rules |
|---|---|
| `catalog.store` | `UNIQUE (tenant_id, code)`; IANA `timezone`, default `Africa/Lagos` |
| `catalog.product` | `UNIQUE (tenant_id, sku)`; `base_unit ∈ {each, kg, g, litre, ml}` |
| `catalog.unit_conversion` | PK `(tenant_id, product_id, unit)`; `factor numeric(24,6) > 0`; the base unit itself cannot be converted |
| `catalog.product_alias` | `UNIQUE (tenant_id, source_system, kind, value_normalized)` |
| `catalog.supplier` | `UNIQUE (tenant_id, code)` |
| `catalog.supplier_product_terms` | pack size, MOQ (packs), pack cost (kobo, NGN), lead time min/max days, validity `[valid_from, valid_to]`; overlapping windows for one supplier-product are excluded by a GiST exclusion constraint (`btree_gist`) |

Codes and SKUs: 1–64 characters, `[A-Za-z0-9][A-Za-z0-9._/-]*`, case kept.

### Alias normalization and collisions

`normalize_text = NFKC → casefold → collapse whitespace → trim`. Punctuation
is significant ("Coke 50cl" ≠ "Coke-50cl"). The normalized value is the key;
the original is kept. Adding an alias that normalizes to an existing alias:

- same product: no-op, returns the existing alias (200);
- different product: `409 alias_conflict` with `existing_product_id`. An alias
  is never silently re-pointed.

Resolution during ingestion (`CatalogSnapshot.resolve`): alias first; for
`by: code` also an exact SKU match. If both match and disagree the row is
`ambiguous_product`. There is no fuzzy matching.

### Units and rounding

`base_qty = quantity × factor`, exact in `Decimal` (Inexact is trapped).
**Rounding rule: never round.** A result with more than 6 fractional digits
is `excess_precision`; a fractional result for a discrete base unit (`each`)
is `non_integer_discrete_quantity`; a result that does not fit
`numeric(24,6)` is `quantity_out_of_range`. Money is integer kobo; a value
with fractions of a kobo is `excess_precision`.

### Catalog is insert-only in v1

The app role has `SELECT, INSERT` on catalog tables, no `UPDATE`/`DELETE`.
Renaming a product, closing supplier terms early, or deleting a wrong alias
is not possible yet. Supplier terms can be superseded by adding a new window
after an open-ended one only if the old window was given an end date.

## Consequences

- A mistaken alias currently cannot be removed. Because aliases decide which
  product a row belongs to, this is the most pressing catalog gap (open
  decision C-1 below).
- `btree_gist` is a trusted extension; the migrator can create it without
  superuser rights on PostgreSQL 13+. On RDS it is on the allowed list.

## Open decisions

| ID | Question |
|---|---|
| C-1 | Catalog edits: alias retirement, product rename, terms end-dating. Needs a versioned (valid-time) design so past imports stay reproducible. |
| C-2 | Product hierarchy (category, brand) and pack hierarchies (carton → pack → each) beyond one factor per unit. |
| C-3 | Tenant lifecycle (suspension, deletion and data retention under NDPA). |
