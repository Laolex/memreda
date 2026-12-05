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

## Forecast preview (ORACLE task 6, ADR 0006 addendum)

| Method and path | Body | Success | Errors |
|---|---|---|---|
| `POST /forecast-previews` | `{store_id, product_ids (1..20, distinct), origin_date, horizon_days? (1..28, default 14), as_of?, seed? (0..2^63-1), policy? (omit for the active policy, `rule_v1`; any other value is 422 `unknown_policy`), compare?: {origins (0..8, default 4), spacing_days (1..28, default 7)}, history_days? (1..366, default 120)}` | 200 preview | 404 `store_not_found` / `product_not_found`; 422 `invalid_horizon`, `invalid_product_list`, `duplicate_product`, `invalid_comparison`, `preview_comparison_too_large` (products x origins > 80), `preview_range_too_long`, `invalid_seed`, `invalid_history_days`, `origin_not_completed` (origin must be before the store-local current date), `as_of_in_future`, `invalid_as_of`, `unknown_policy`; 409 retryable `transaction_conflict` |

Reads need any role (a preview writes nothing). The active policy is `rule_v1`
(task 20a): `negbin` for smooth products in a discrete unit, else `historical_mean`; the
baseline is `historical_mean`, or `naive` when the primary is `historical_mean`; candidates the
rule does not ask are `not_applicable` with a `rule:` reason. Previews and stored runs compute
no cumulative windows until task 24 (`windows_unavailable_reason: "deferred_performance"`), so a
stored run keeps the preview's `content_sha256`. Response:

- `persisted: false`, `value_kind: "estimated"`, `data_origin` (`live` | `demonstration`),
  `status` (`completed` | `completed_with_failures`), `as_of` (the knowledge time used),
  `quantile_grid` (`q9-v1`), `config_sha256`, `content_sha256`, `run_metadata` (code version,
  lock hash, platform; `unknown` values are flagged), `counts`.
- `series`: exactly one entry per requested product, in request order. Each has `outcome`
  (`produced` | `not_produced`), `reason_code` and `reason_text` when not produced
  (`unsupported_input`, `cold_start`, `stale_history`, `censored_history`,
  `insufficient_history`, `no_demand_observed`, `model_ineligible`, `model_failure`),
  `data_summary`, `history` (each date with `state`; masked days have
  `quantity_base_qty: null`, never `"0"`), `primary` and `baseline` (model, fallback chain,
  flags with severity and text, `forecast` per target date with nine quantiles, median and
  mean as decimal strings, `output_sha256`; `windows`: cumulative windows `k = 1..H` with
  quantiles, analytic mean, `method`, `mc_paths` and `dependence` when the model defines
  a joint distribution, else `[]` with `windows_unavailable_reason`), and `provenance` (`input_sha256`,
  `input_batch_ids` including coverage-claim batches, `series_seed`, exposure).
  A product that is not produced is **unknown demand**, not zero demand.
- `comparison` (when `compare.origins > 0`): a class A rolling-origin report
  (`evidence_class: "A_statistical_rolling_origin"`, `optimistic: true`, notice `L-E1`),
  per-model metrics by stratum, and model-versus-baseline comparisons. Groups under 200
  targets are `withheld`. Only the pooled comparison has a bootstrap interval; other slices
  carry `interval_not_computed`. This is not an estimate of production accuracy.
- The same request with the same `as_of` returns the same `content_sha256`.

## Stored forecast runs (ORACLE tasks 19 and 20)

| Method and path | Role | Success | Errors |
|---|---|---|---|
| `POST /forecast-runs` | analyst, admin | 201 new run; 200 the run stored earlier for this `client_request_id` (`created: false`) | 403 `insufficient_role`; 404 `store_not_found` / `product_not_found`; 409 `client_request_mismatch` (same key, different body), retryable `transaction_conflict`; 422 as the preview, plus `unknown_policy` |
| `GET /forecast-runs?store_id&origin_date&cursor&limit` | any | 200 `{items: [header], next_cursor}`, newest first | 404 `store_not_found`; 422 `invalid_cursor` |
| `GET /forecast-runs/{id}` | any | 200 header, `config`, `platform`, series summaries | 404 `forecast_run_not_found` |
| `GET /forecast-runs/{id}/series?outcome&reason_code&product_id` | any | 200 series summaries | 404 `forecast_run_not_found` |
| `GET /forecast-series/{id}` | any | 200 the full stored series and its run header | 404 `forecast_series_not_found` |
| `GET /forecasts/latest?store_id&product_id` | any | 200 `{primary, baseline}` from the newest run (by origin, then generation time) whose primary was produced | 404 `store_not_found`, `product_not_found`, `forecast_not_found` |
| `POST /forecast-runs/{id}/verify` | analyst, admin | 200 verdict; writes nothing | 403 `insufficient_role`; 404 `forecast_run_not_found`; 422 `policy_unavailable` (the run used a policy this server does not run) |

`body` of `POST /forecast-runs`: `{client_request_id, store_id, product_ids, origin_date,
horizon_days?, as_of?, seed?, policy_id?}` (`policy_id` omitted: the active policy). Run headers carry `as_of`, `generated_at`,
policy, seed, `config_sha256`, `request_sha256`, `content_sha256`, `run_sha256`, code version,
lock hash, run flags, counts, `data_origin` and `value_kind: "estimated"`. Every stored day has
all nine quantiles; its `median_base_qty` is the 0.50 quantile, never given alone (I-F5).

**Verify** recomputes the run at its stored `as_of` (later imports do not change the answer,
I-D11) with the policy and configuration stored in the run's own config document, so runs of an
earlier policy stay verifiable, and returns `result`:

- `match`: the stored record agrees with its own `run_sha256`, and every recomputed input,
  outcome, configuration and output hash equals the stored one.
- `match_within_tolerance`: the platform fingerprint differs and an output hash differs, but
  every stored number agrees within a relative `0.000001` (integer quantiles of discrete
  products exactly).
- `mismatch`: anything else, with `first_difference: {field, stored, recomputed}`. A stored
  row changed after the write is reported as `run_sha256`.

## Backtests (ORACLE task 12)

| Method and path | Body | Success | Errors |
|---|---|---|---|
| `POST /backtests` | `{store_id, product_ids (1..50, distinct), evidence_class? ("A" \| "B", default "A"), horizon_days? (1..28, default 14), n_origins? (1..26, default 8), spacing_days? (1..28, default 7), last_origin?, as_of?, seed?, pre_exposure_policy? ("mask" \| "keep"), origin_lag_hours? (0..24, default 6), maturity_days? (0..60, default 7), min_known_fraction? ((0, 1], default 0.8)}` | 200 report | 403 `insufficient_role`; 404 `store_not_found` / `product_not_found`; 422 `backtest_too_large` (products x origins > 160), `invalid_origins`, `invalid_horizon`, `invalid_product_list`, `duplicate_product`, `invalid_seed`, `invalid_known_fraction`, `invalid_origin_lag`, `invalid_maturity`, `no_history`, `targets_in_future`, `knowledge_time_unreconstructable`, `no_scorable_origin`, `as_of_in_future` |
| `POST /backtests/exposure-policy-comparison` | the same, without `pre_exposure_policy` | 200 comparison | as above, plus 422 `policy_not_allowed` |

Backtests need the `analyst` or `admin` role: they write nothing, but one request can take
about 30 seconds. Nothing is stored (stored backtests are task 21).

- Origins step back `spacing_days` from `last_origin`. By default `last_origin` is the latest
  origin whose targets are all on or before the store's last committed day; for class B it is
  also early enough for its actuals to be mature.
- **Class A** reads everything known at `as_of` once and cuts folds from it. The report says
  `optimistic: true` with notice `L-E1`: it ignores when the data arrived.
- **Class B** replays each origin `t` with the data recorded by `t + 1 day` at
  `origin_lag_hours` store time, and scores it with the actuals recorded `maturity_days` after
  the day after its last target. `origin_knowledge` lists, per origin, both knowledge times,
  `known_fraction` (training days known then over training days known now) and whether it was
  included. Origins below `min_known_fraction` are left out as
  `knowledge_time_unreconstructable`; origins whose actuals are not yet mature as
  `actuals_not_mature`; both are counted in `origins_excluded`. If no origin is left the
  request fails with 422 and `excluded_origins`. A class B request is never answered with
  class A results.
- The report has `evidence_class`, `optimistic`, `notice`, `persisted: false`,
  `value_kind: "estimated"`, `data_origin`, `origins`, `pre_exposure_policy`,
  `config_sha256`, `folds_requested`, `folds_rejected_by_data_gate`, `availability` per
  model, `metrics` per model (stratum counts including `missing`, headline and per-stratum
  blocks; groups under 200 targets are `withheld`), `metrics_by_slice` (series class and
  horizon bucket; sparse classes have WAPE null), and `comparisons` against the baseline.
- The comparison endpoint runs the request once with `mask` and once with `keep` at one
  knowledge time and returns both reports plus `keep_vs_mask` per model, computed on the
  targets both scored. It is evidence for decision D-F2, not a recommendation.
- The same request with the same `as_of` returns the same body. None of these numbers is an
  estimate of production accuracy.

## Decisions (ADR 0001, unchanged)

`POST /recommendations/{id}/decisions` with `Idempotency-Key`.
