# Data contracts: catalog and ingestion

Authoritative DDL: `backend/migrations/versions/0003_*.py` and `0004_*.py`.
All tables have `tenant_id` (FK to `core.tenant`) and RLS on `app.tenant_id`.

## Inputs: CSV files and mapping profiles

A mapping profile (`MappingProfileSpec`, versioned, immutable, SHA-256 of
canonical JSON) declares every format property. Nothing is inferred.

| Property | Values |
|---|---|
| `dataset_kind` | `sales_daily`, `sales_lines`, `inventory_snapshot` |
| `file.encoding` | `utf-8`, `utf-8-sig`, `cp1252` |
| `file.delimiter`, `file.quotechar` | one character each, distinct, not a line break |
| `file.header_row` | 1–100 (rows before it are ignored) |
| `file.header_case_insensitive` | default `false` |
| `columns` | canonical field → `{source_column}` or `{constant}` (constants only for `unit`, `currency`) |
| `line_id_columns` | `sales_lines` only; joined with U+001F |
| `date_format`, `datetime_format` | `strptime` formats; must contain year, month, day (and hour, minute); `%I` requires `%p` |
| `snapshot_time_of_day` | required for date-only inventory snapshots |
| `number` | `decimal_separator` (`.`/`,`), `thousands_separator` (`,` `.` space or none), `strip_tokens` (e.g. `₦`, `NGN`) |
| `product_match` | `{by: code | name, source_system}` |
| `currency` | `NGN` |

Canonical fields per kind:

| Kind | Required | Optional |
|---|---|---|
| `sales_daily` | `business_date`, `product_ref`, `quantity` | `unit`, `revenue`, `unit_price`, `currency` |
| `sales_lines` | `sold_at`, `product_ref`, `quantity` | `unit`, `revenue`, `unit_price`, `currency` |
| `inventory_snapshot` | `product_ref`, `on_hand_quantity`, and exactly one of `observed_at` / `business_date` | `unit` |

Money columns are in major units (naira) and are stored as integer kobo.
Datetimes without an offset are interpreted in the store timezone;
nonexistent or repeated local times are rejected.

## Limits (synchronous ingestion; measured, ADR 0004)

| Setting | Default | Effect when exceeded |
|---|---|---|
| `MEMREDA_INGEST_MAX_FILE_BYTES` | 10,485,760 (10 MiB) | upload refused: `413 file_too_large`, nothing stored |
| `MEMREDA_INGEST_MAX_ROWS` | 10,000 data rows | batch fails: `too_many_rows` |
| `MEMREDA_INGEST_MAX_COLUMNS` | 200 | batch fails: `too_many_columns` |
| `MEMREDA_INGEST_MAX_CELL_CHARS` | 4,096 | that row is rejected: `cell_too_long` |
| `MEMREDA_INGEST_MAX_BLANK_LINES` | 10,000 | batch fails: `too_many_blank_lines` |

Fixed rules: quantities have at most 18 integer and 6 fractional significant digits
(`numeric(24,6)`, trailing zeros ignored) before and after unit conversion; conversion
factors at most 12 integer and 6 fractional digits; money is whole kobo within
`bigint`; coverage and query ranges at most 366 days; at most 100 products per
daily-sales query. The defaults were chosen from measurements; raise them only after
re-measuring (`make measure-ingestion`) or moving validation and commit to a background
job. Validation and commit are synchronous; the largest file at the default limit
took roughly 8-25 s per step on a development machine (ADR 0004).

## Validation codes

Severity is fixed per code (`ingestion/domain/issues.py`).

| Level | Codes |
|---|---|
| File (batch fails) | `encoding_error` (with `byte_offset`), `malformed_csv` (incl. NUL bytes), `header_missing`, `required_column_missing`, `duplicate_header`, `too_many_rows`, `too_many_columns`, `too_many_blank_lines`, `no_data_rows` |
| Row error (rejected) | `wrong_column_count`, `cell_too_long`, `required_value_missing`, `invalid_date`, `invalid_datetime`, `ambiguous_local_time`, `invalid_number`, `excess_precision`, `quantity_out_of_range`, `negative_quantity`, `negative_revenue`, `negative_price`, `non_integer_discrete_quantity`, `unknown_product`, `ambiguous_product`, `unknown_unit`, `unsupported_currency`, `future_date`, `duplicate_identity_in_file`, `conflicts_with_committed`, `granularity_conflict`, `overlapping_unidentified_lines`, `date_covered_by_other_batch` |
| Warning (accepted, flagged) | `revenue_price_mismatch` |
| Info | `formula_like_value`, `whitespace_trimmed`, `zero_quantity_row`, `zero_on_hand`, `blank_line_skipped` (one per run of consecutive blank lines; `details`: `first_line`, `last_line`, `count`), `blank_lines_summarized` (one issue for all runs beyond the first 100; `details`: `runs`, `lines`) |

Each issue has `line_number` (1-based physical line), `column`, `raw_value`
(exact source text), `message` and `details` (for conflicts, the
`conflicting_batch_id`).

## Stored records

| Table | Contents | Mutability |
|---|---|---|
| `ingestion.source_file` | `content_sha256`, `byte_size`, `storage_key`; unique per tenant and hash. The stored bytes are re-hashed before every validation and commit | insert-only |
| `ingestion.mapping_profile` | `name`, `version`, `spec` (jsonb), `spec_sha256` | insert-only |
| `ingestion.import_batch` | store, file, profile, kind, client file name (metadata only), state, `latest_run`, `committed_at` | state transitions only (trigger) |
| `ingestion.raw_row` | `line_number`, `cells text[]` exactly as read; id = uuid5(batch, line). Blank lines are not rows | insert-only |
| `ingestion.validation_run` | per run: counts, `result_sha256`, quality profile (jsonb) | insert-only |
| `ingestion.row_issue` | issues per `(batch, run)`, ordered by `ordinal` | insert-only |
| `ingestion.sales_observation` | `business_date`, `granularity` (daily/line), `sold_at`, `line_id`, `source_quantity`/`source_unit`, `quantity_base_qty`, `revenue_minor`, `unit_price_minor`, `currency`, `value_kind='observed'`, `recorded_at`; FK to its raw row (unique) | insert-only |
| `ingestion.inventory_snapshot` | `observed_at`, `business_date`, source and base quantities, `value_kind='observed'`, `recorded_at` | insert-only |
| `ingestion.coverage_record` | `[start_date, end_date]`, `scope='all_products'`, one per batch | insert-only |
| `ingestion.batch_retraction` | reason, actor, `recorded_at`, one per batch | insert-only |

## Quality profile (per validation run)

`rows_total`, `rows_accepted`, `rows_rejected`, `rows_with_warnings`,
`blank_lines_skipped`, `issues_by_code`, `duplicate_key_groups`,
`business_date_min/max` and `dates_with_accepted_rows` (accepted rows),
`dates_with_rejected_rows`, `rejected_rows_without_date`,
`blank_line_runs`, `distinct_products`, `zero_quantity_rows`, `quantity_base_total` (exact
decimal string), `revenue_minor_total`, `rows_with_revenue`,
`value_kind: "observed"`. Counts only; nothing is estimated.

## Output: daily sales as of a knowledge time

One entry per requested `(product, business_date)`:

| Field | Meaning |
|---|---|
| `status` | `observed`, `observed_zero`, `missing` |
| `quantity_base_qty` | exact decimal string; `null` iff `missing` |
| `value_kind` | `observed` (exactly one daily row), `derived` (sum of lines or coverage zero), `null` if missing |
| `observation_count`, `batch_ids` | contributing observations |
| `inventory_snapshots`, `zero_on_hand_snapshots` | stock evidence that business date |
| `censoring` | `possibly_censored`, `no_stockout_observed`, `no_inventory_evidence` |
| `coverage_batch_id` | Set only for `observed_zero` that comes from a coverage claim: the batch that made the claim. `null` for sales days, explicit zero rows and `missing` |

Only batches committed at or before `as_of` and not retracted at or before
`as_of` contribute.

## Encodings that must stay stable

- **Receipt line id** (identity key for `sales_lines`): a JSON array of the trimmed
  `line_id_columns` values in profile order, for example `["R1","1"]`. Injective:
  no value can imitate a separator.
- **`validation_run.result_sha256`**: SHA-256 over one JSON array per accepted row,
  newline-terminated: `["sales"|"inventory", line_number, product_id, ...]` with
  decimals as canonical plain text (`decimal_str`) and `null` for absent values.
  Deterministic across processes. A golden value is pinned in
  `tests/unit/test_identity_encoding.py`; changing the format invalidates every stored
  hash and needs a new format version. Hashes written before task 03A use the old
  format; batches validated before it must be validated again before commit.

## Knowledge time and `as_of`

`recorded_at` is a logical ingestion time, assigned under the store's exclusive lock and
strictly increasing per store. `as_of = K` selects batches with `recorded_at <= K` not
retracted at or before K. K must be strictly earlier than the server's current time.
Omitted K means the latest instant before now, and the response states it. See ADR 0004.
