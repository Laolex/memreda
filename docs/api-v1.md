# API contract: `/api/v1`

Every route except `/healthz` and `/readyz` requires `Authorization`
(development: `Dev <token>`; production: no provider yet, so 401). Errors are
`application/problem+json` with a stable `code`; other tenants' ids return
404. Request bodies reject unknown fields. Decimals are JSON strings.

Roles: reads need `viewer`, `analyst`, `approver` or `admin`. Catalog and
ingestion writes need `analyst` or `admin`. Decisions need `approver` and a
human actor (ADR 0001).

## Catalog

| Method and path | Body / query | Success | Errors |
|---|---|---|---|
| `POST /stores` | `{code, name, timezone?}` | 201 store | 409 `duplicate_store_code`, 422 `invalid_store_code` / `invalid_timezone` |
| `GET /stores` | `after?` (code), `limit` ≤ 500 | 200 list | |
| `GET /stores/{id}` | | 200 | 404 `store_not_found` |
| `POST /products` | `{sku, name, base_unit}` | 201 | 409 `duplicate_sku`, 422 `invalid_sku` / `invalid_base_unit` |
| `GET /products`, `GET /products/{id}` | `after?`, `limit` | 200 | 404 `product_not_found` |
| `POST /products/{id}/unit-conversions` | `{unit, factor: "24"}` | 201 (same factor again: 201, unchanged) | 409 `conversion_conflict`, 422 `invalid_conversion_factor` / `base_unit_conversion_forbidden` / `invalid_unit` |
| `GET /products/{id}/unit-conversions` | | 200 | |
| `POST /products/{id}/aliases` | `{source_system, kind: code\|name, value}` | 201 new, 200 already present | 409 `alias_conflict` (`existing_product_id`) |
| `GET /products/{id}/aliases` | | 200 | |
| `POST /suppliers` | `{code, name}` | 201 | 409 `duplicate_supplier_code` |
| `GET /suppliers` | `after?`, `limit` | 200 | |
| `POST /suppliers/{id}/product-terms` | `{product_id, pack_size_base_qty, moq_packs, unit_cost_minor, currency, lead_time_days_min, lead_time_days_max, valid_from, valid_to?}` | 201 | 409 `terms_overlap`, 422 `invalid_pack_size` / `invalid_moq` / `invalid_lead_time` / `invalid_validity` |
| `GET /suppliers/{id}/product-terms` | | 200 | 404 `supplier_not_found` |

Any write by an actor whose tenant has not been provisioned: 409
`referenced_entity_missing`.

## Ingestion

| Method and path | Body / query | Success | Errors |
|---|---|---|---|
| `POST /mapping-profiles` | `{name, spec}` | 201 `{id, name, version, spec_sha256, …}`; same name creates the next version | 422 `required_field_unmapped` / `invalid_mapping` / `invalid_date_format` / `invalid_profile` |
| `GET /mapping-profiles/{id}` | | 200 | 404 |
| `POST /import-batches?store_id=&profile_id=` | raw body, at most 10 MiB by default; `Content-Type: text/csv` (or `application/vnd.ms-excel`, `text/plain`); optional `X-Original-Filename` | 201 batch (`uploaded`) | 409 `duplicate_import` (`existing_batch_id`, `existing_state`), 413 `file_too_large`, 415 `unsupported_media_type`, 422 `empty_file`, 404, 503 `storage_unavailable` |
| `GET /import-batches/{id}` | | 200 batch with `latest_validation` (counts, `result_sha256`, `quality_profile`) | 404 |
| `POST /import-batches/{id}/validate` | | 200 batch (`validated` or `failed` with `failure_code`, e.g. `too_many_rows`, `too_many_blank_lines`). Synchronous: about 1 ms per row on a development machine | 409 `invalid_batch_state`, 500 `source_file_integrity_failure` (stored bytes no longer match their hash; nothing is written) |
| `GET /import-batches/{id}/issues` | `run?`, `severity?`, `code?`, `after?` (ordinal), `limit` ≤ 500 | 200 `{run_number, issues, next_after}` | 404 |
| `POST /import-batches/{id}/commit` | `{validation_run, accept_partial, coverage?: {start_date, end_date}}`. Synchronous; holds the store's exclusive lock for its duration, so same-store reads can get a retryable 409 meanwhile | 200 `{batch, observations_created, coverage_record_id, coverage_dates_without_rows}` | 409 `invalid_batch_state` / `stale_validation_run` / `partial_not_accepted` / `nothing_to_commit` / `conflicts_with_committed`, 422 `coverage_on_inventory` / `invalid_coverage_range` / `coverage_blocked_by_rejections` / `coverage_overlap` / `coverage_overlaps_other_data` |
| `POST /import-batches/{id}/reject` | | 200 (`rejected`) | 409 `invalid_batch_state` |
| `POST /import-batches/{id}/retract` | `{reason}` | 200 (`retracted`) | 409 `invalid_batch_state`, 422 `reason_required` |
| `GET /daily-sales` | `store_id`, `product_id` (repeat, ≤ 100), `from`, `to` (≤ 366 days), `as_of?` (with offset; strictly earlier than now; default is the latest instant before now, echoed in the response) | 200 `{as_of, store_id, entries}` (see data-contracts.md) | 404 store/product, 409 `transaction_conflict` (retryable: a commit of this store held the lock longer than the lock timeout), 422 `as_of_in_future` / `invalid_date_range` / `invalid_as_of` |
| `GET /observations/{id}/trace` | | 200 observation, raw row (line number, exact cells), batch, profile version and hash, source file hash | 404 |

## Data Workspace read models (task 04, ADR 0005)

Read-only; all need a viewer-or-higher role. Responses are the generated
OpenAPI schema (`frontend/src/api/schema.d.ts` is generated from it).

| Method and path | Purpose |
|---|---|
| `GET /me` | Caller identity, roles, tenant `{id, name, data_origin: live\|demonstration}` |
| `GET /catalog/summary` | Counts and status for the Command Center |
| `GET /catalog/findings` | Catalog validation findings (e.g. products without conversions or supplier terms) |
| `GET /products?q=` | Substring search over SKU, name and normalized alias; LIKE wildcards are escaped; no fuzzy matching |
| `GET /products/{id}/supplier-terms` | Supplier terms and lead times for one product |
| `GET /mapping-profiles` | Profiles, latest version per name by default |
| `GET /import-batches` | Batch list with `origin` (`upload`\|`seed`), state, counts; opaque base64url `after` cursor |
| `GET /import-batches/{id}` | Detail: source file hash, runs, events (commit, withdrawal), `latest_validation` including quality profile |
| `GET /import-batches/{id}/raw-rows/{line}` | Exact raw cells of one source line |
| `GET /issue-codes` | Catalogue of issue codes with plain-language title, explanation, level |
| `GET /ingestion/unresolved-references` | Source values not yet resolved to a product (for alias resolution) |
| `GET /data-quality` | Coverage per store and product over a window (at most 366 days, 500 products) and `as_of`: observed, observed-zero and missing days, rejected and duplicate counts, potentially censored days, warnings. Missing days are reported as `missing`, never as zero |

## Decisions (ADR 0001, unchanged)

`POST /recommendations/{id}/decisions` with `Idempotency-Key`.
