# Requirements: Retail Data Ingestion

## Introduction

This feature lets a retailer upload sales and inventory data exported from
their own systems. Memreda keeps the original file unchanged, maps it to
canonical observations through an explicit, versioned mapping profile,
reports every validation problem at row and field level, and commits accepted
observations only after an explicit user action. Downstream modules read
observations through an as-of query that separates observed sales, true zeros,
and missing data.

This spec also includes the minimal catalog (stores, products, product aliases,
unit conversions) that ingestion needs to resolve products.

Invariants referenced: I-D1 to I-D11 in `.kiro/steering/mathematical-invariants.md`.

### In scope

- CSV files only (UTF-8, UTF-8 with BOM, Windows-1252).
- Three dataset kinds: `sales_daily` (one row per product per day),
  `sales_lines` (one row per sale line with a timestamp), and
  `inventory_snapshot` (on-hand count at an instant).
- One store per import batch.
- Batch retraction (the only correction mechanism in v1).

### Out of scope (v1)

- XLSX and other formats; automatic format detection; multi-store files.
- Returns, refunds, transfers, receipts, wastage.
- Imputation or estimation of any kind.
- Automatic creation of products from unknown codes.
- Asynchronous background processing (see design, decision D-3).

### Glossary

Terms follow `.kiro/steering/domain-model.md`. *Active observation as of K*
means an observation from a batch committed at or before K and not retracted
at or before K.

### Configurable limits (initial defaults, not based on measurement)

`MAX_FILE_BYTES = 52_428_800` (50 MiB), `MAX_ROWS = 500_000`,
`MAX_COLUMNS = 200`, `MAX_CELL_CHARS = 4_096`, `MAX_COVERAGE_DAYS = 366`,
`MAX_QTY_DECIMALS = 6`.

---

## Requirement 1: Minimal catalog

**User story:** As an analyst, I want to register stores, products, unit
conversions and source aliases, so that imported rows can be resolved to
known products.

### Acceptance criteria

1. WHEN an analyst creates a store with a unique `code` and a valid IANA
   `timezone`, THE system SHALL persist it and return it with a generated ID.
   If no timezone is given, it SHALL default to `Africa/Lagos`.
2. WHEN an analyst creates a product with a unique `sku` and a `base_unit`,
   THE system SHALL persist it.
3. WHEN an analyst adds a unit conversion `(product, unit, factor)` with
   factor > 0, THE system SHALL persist the exact decimal factor.
4. WHEN an analyst adds an alias `(source_system, kind ∈ {code, name}, value)`
   for a product, THE system SHALL store the normalized value (see design
   §4.6) and use it for resolution.
5. THE system SHALL scope all catalog entities to the caller's tenant.

### Failure cases

- F1.1 Duplicate store `code` or product `sku` within a tenant → `409 conflict`
  with code `duplicate_store_code` / `duplicate_sku`.
- F1.2 Unknown timezone → `422` with code `invalid_timezone`.
- F1.3 Factor ≤ 0, non-numeric, or more than 6 decimal places → `422`
  `invalid_conversion_factor`.
- F1.4 A unit conversion for the product's base unit → `422`
  `base_unit_conversion_forbidden`. The base unit factor is always 1.
- F1.5 An alias whose normalized value already maps to a different product
  for the same tenant, source_system and kind → `409 alias_conflict`.
- F1.6 Requests referencing another tenant's entities → `404` (no disclosure
  that the entity exists).

---

## Requirement 2: Mapping profiles

**User story:** As an analyst, I want to describe how a source export's columns
map to canonical fields, so that the same export format can be imported
repeatedly without guessing.

### Acceptance criteria

1. WHEN an analyst submits a valid mapping profile, THE system SHALL store it
   immutably as `(name, version)` with a SHA-256 of its canonical JSON.
2. WHEN an analyst submits a profile with an existing `name`, THE system SHALL
   create the next version. Earlier versions SHALL remain unchanged and usable.
3. THE profile SHALL explicitly declare: dataset kind, encoding, delimiter,
   header row, column-to-field mapping, date and/or datetime format, number
   format, product match method, quantity unit source, and currency. The
   system SHALL NOT infer any of these at import time.
4. FOR `inventory_snapshot` profiles that map only a date (no time), THE
   profile SHALL declare `snapshot_time_of_day` explicitly.

### Failure cases

- F2.1 A required canonical field for the dataset kind is unmapped → `422
  required_field_unmapped`.
- F2.2 Two canonical fields mapped to the same source column where that is
  not allowed, or an unknown canonical field → `422 invalid_mapping`.
- F2.3 Invalid or ambiguous date format (for example, missing a year
  directive) → `422 invalid_date_format`.
- F2.4 The same character used as decimal and thousands separator → `422
  invalid_number_format`.
- F2.5 Unsupported encoding or a delimiter longer than one character → `422`.
- F2.6 Any attempt to modify an existing profile version → `405`/`409`;
  there is no update endpoint.

---

## Requirement 3: Upload and preserve source files

**User story:** As an analyst, I want to upload an export file, so that it is
kept exactly as provided and can be processed.

### Acceptance criteria

1. WHEN an analyst uploads a file with a store ID and profile ID, THE system
   SHALL store the exact bytes, compute `content_sha256`, and create an
   ImportBatch in state `uploaded` (I-D1).
2. THE system SHALL record the uploader, upload time (UTC), byte size, the
   declared media type, and the original filename as metadata only.
3. IF the same tenant has already uploaded identical bytes, THEN THE system
   SHALL reuse the stored SourceFile rather than storing a second copy.
4. IF a non-terminal or committed batch already exists for the same
   (tenant, store, content hash, profile version), THEN THE system SHALL refuse
   to create a duplicate and SHALL return the existing batch ID (I-D7). This
   makes client retries after a dropped connection safe.
5. Retrieving the stored file SHALL return bytes whose SHA-256 equals
   `content_sha256`.

### Failure cases

- F3.1 File larger than `MAX_FILE_BYTES` → `413 file_too_large`. Nothing is
  stored.
- F3.2 Empty file (0 bytes) → `422 empty_file`.
- F3.3 Media type not in {`text/csv`, `application/vnd.ms-excel`,
  `text/plain`} → `415 unsupported_media_type`.
- F3.4 Store or profile not found for the tenant → `404`.
- F3.5 Duplicate per AC 3.4 → `409 duplicate_import`, with `existing_batch_id`.
- F3.6 Object storage write fails → `503 storage_unavailable`. No batch row is
  created.

---

## Requirement 4: Parse and validate

**User story:** As an analyst, I want every problem in my file reported
precisely, so that I can fix the source or the mapping before committing.

### Acceptance criteria

1. WHEN validation is requested for a batch in `uploaded` or `validated`,
   THE system SHALL decode and parse the file according to the profile, store
   each data row as a RawRow with its 1-based physical line number and
   original cell text (I-D2), and produce a new validation run.
2. THE system SHALL evaluate every row and SHALL NOT stop at the first error.
3. FOR each problem, THE system SHALL record a RowIssue with `code`,
   `severity`, `row_number`, `column` (where applicable), the offending raw
   value, and a human-readable message.
4. THE system SHALL parse dates and datetimes only with the profile's
   declared format. Values that do not match SHALL be errors and SHALL NOT be
   guessed.
5. THE system SHALL parse numbers as exact decimals according to the
   profile's number format. It SHALL NOT round.
6. THE system SHALL convert quantities to the product's base unit as
   `source_qty × factor` exactly (I-D8).
7. WHERE a datetime has no UTC offset, THE system SHALL interpret it in the
   store's timezone. `business_date` SHALL be the local date in the store's
   timezone.
8. THE system SHALL resolve products only through aliases or an exact SKU
   match, as declared by the profile.
9. WHEN validation completes, the batch SHALL move to `validated` with counts
   of total, accepted, warning-only, and rejected rows.
10. WHEN validation is re-run (for example after adding an alias), THE system
    SHALL reuse the stored RawRows, increment the validation run number, and
    report issues for the new run only.
11. Validation SHALL NOT create any canonical observation.

### Failure cases: file level (batch → `failed`, no rows accepted)

- F4.1 Bytes not decodable in the declared encoding → `encoding_error`
  (byte offset reported).
- F4.2 Header row absent, or a required mapped column not present →
  `header_missing` / `required_column_missing`.
- F4.3 Duplicate header names among mapped columns → `duplicate_header`.
- F4.4 More than `MAX_ROWS` data rows or `MAX_COLUMNS` columns →
  `too_many_rows` / `too_many_columns`.
- F4.5 No data rows after the header → `no_data_rows`.
- F4.6 Unterminated quoted field → `malformed_csv` (line reported).

### Failure cases: row level (severity `error`, row rejected)

- F4.7 `wrong_column_count`; `cell_too_long`.
- F4.8 `required_value_missing` (empty or whitespace only).
- F4.9 `invalid_date`, `invalid_datetime`, `ambiguous_local_time`.
- F4.10 `invalid_number` (including scientific notation and multiple decimal
  separators); `excess_precision` (> `MAX_QTY_DECIMALS`).
- F4.11 `negative_quantity`; `negative_revenue`.
- F4.12 `non_integer_discrete_quantity` (a fractional quantity where the
  product's base unit is `each`, after conversion).
- F4.13 `unknown_product`; `ambiguous_product`; `unknown_unit` (no conversion
  defined for that product).
- F4.14 `future_date` (business date after "today" in the store timezone per
  the injected Clock).
- F4.15 `duplicate_identity_in_file`: two rows share the same identity key
  (design §4.8).
- F4.16 `conflicts_with_committed`: the identity key matches an active
  observation from another batch, or a `sales_lines` row and an active
  `sales_daily` observation (or the reverse) share the same store, product and
  business date.

### Warnings and info (row accepted)

- W4.1 `formula_like_value` (cell starts with `=`, `+`, `-`, `@`, tab, or CR
  and is not a valid number) → info.
- W4.2 `whitespace_trimmed` → info.
- W4.3 `zero_quantity_row` → info.

### Batch-level validation errors

- F4.17 For `sales_lines` without a mapped `line_id`, if any business date in
  the batch overlaps an active `sales_lines` batch for the same store →
  `overlapping_unidentified_lines`. All rows on overlapping dates are rejected,
  because duplicates cannot be told apart from repeated sales.
- F4.18 Validation requested on a batch in `committed`, `rejected`,
  `retracted` or `failed` → `409 invalid_batch_state`.

---

## Requirement 5: Commit

**User story:** As an analyst, I want to review the validation result and
explicitly commit it, so that only data I have accepted becomes available to
forecasting.

### Acceptance criteria

1. WHEN an analyst commits a `validated` batch, giving the validation run
   number they reviewed, THE system SHALL, in one database transaction,
   create one canonical observation per accepted row, record any coverage
   claim, set `recorded_at` to the single commit timestamp, and move the batch
   to `committed`.
2. IF the batch has rejected rows, THEN commit SHALL require
   `accept_partial = true`. Otherwise it SHALL fail.
3. Every observation SHALL reference its RawRow and batch and carry
   `value_kind = observed` (I-D3, I-D6).
4. The number of observations created SHALL equal the number of accepted rows
   (I-D4).
5. Before inserting, THE system SHALL re-check conflicts with other active
   batches for the same store inside the commit transaction.
6. WHERE the dataset kind is `sales_daily` or `sales_lines`, THE analyst MAY
   submit a coverage claim `[start_date, end_date]` stating that the file
   reports all sales of all products at the store on those dates.

### Failure cases

- F5.1 The batch is not in `validated` → `409 invalid_batch_state`.
- F5.2 The submitted validation run ≠ the latest run → `409
  stale_validation_run`.
- F5.3 Rejected rows exist and `accept_partial` is not true → `409
  partial_not_accepted`.
- F5.4 Zero accepted rows → `409 nothing_to_commit`.
- F5.5 Coverage claim invalid: `start > end`, `end` after today, longer than
  `MAX_COVERAGE_DAYS`, on an inventory dataset, or overlapping an active
  coverage record for the store → `422` with codes `invalid_coverage_range` /
  `coverage_on_inventory` / `coverage_overlap`.
- F5.6 Coverage blocked by rejections: a rejected row has a business date in
  the range, or a rejected row has no determinable business date → `422
  coverage_blocked_by_rejections`. Otherwise a rejected row would be read as a
  zero (I-D5).
- F5.7 A conflict appears between validation and commit → `409
  conflicts_with_committed`, and the transaction is rolled back.
- F5.8 Any database error → the transaction is rolled back, the batch stays
  `validated`, and no partial observations exist.

---

## Requirement 6: Reject and retract

**User story:** As an analyst, I want to abandon a bad upload or withdraw a
committed batch, so that wrong data stops being used without erasing history.

### Acceptance criteria

1. WHEN an analyst rejects a batch in `uploaded` or `validated`, THE system
   SHALL move it to `rejected`. Its raw rows and issues remain stored.
2. WHEN an analyst retracts a `committed` batch with a reason, THE system
   SHALL insert a retraction record with `recorded_at`, and move the batch to
   `retracted`. Observations and coverage SHALL NOT be updated or deleted.
3. After retraction at time R, as-of queries with K ≥ R SHALL exclude the
   batch, and queries with K < R SHALL still include it (I-D11).
4. After retraction, the same file MAY be imported again as a new batch.

### Failure cases

- F6.1 Reject on `committed`/`retracted`/`failed`/`rejected` → `409
  invalid_batch_state`.
- F6.2 Retract on anything but `committed` → `409 invalid_batch_state`.
- F6.3 Missing or empty reason → `422 reason_required`.

---

## Requirement 7: Read observations as of a knowledge time

**User story:** As a downstream module (forecasting, evaluation), I need daily
sales with explicit status as known at a given time, so that I never mistake
missing data for zero and never see data from after my cutoff.

### Acceptance criteria

1. GIVEN store S, products P, dates [from, to] and knowledge time K, THE
   system SHALL return one entry per (product, date) with
   `status ∈ {observed, observed_zero, missing}`.
2. `observed`: one or more active observations exist. `quantity_base_qty` is
   their exact sum. `value_kind` is `observed` for exactly one `sales_daily`
   row and `derived` otherwise. Contributing batch IDs are listed.
3. `observed_zero`: no active observation exists, and an active coverage
   record covers the date. Quantity is 0.
4. `missing`: neither. Quantity is `null` (I-D5).
5. Only rows and coverage from batches committed at or before K and not
   retracted at or before K are used (I-D11).
6. If K is omitted, THE system SHALL use the current Clock time and SHALL
   echo the K it used in the response.
7. Sums over any sub-range SHALL equal the sum of the underlying observations
   (I-D10).

### Failure cases

- F7.1 `from > to`, or range longer than `MAX_COVERAGE_DAYS` → `422`.
- F7.2 Unknown store or product for the tenant → `404`.
- F7.3 K in the future relative to the Clock → `422 as_of_in_future`.

---

## Requirement 8: Traceability and audit

**User story:** As an analyst or auditor, I want to trace any observation back
to the exact source cell, so that I can verify and explain it.

### Acceptance criteria

1. GIVEN an observation ID, THE system SHALL return its RawRow (line number,
   original cells), its batch, its profile version, and the SourceFile hash.
2. THE system SHALL keep SourceFiles, RawRows, observations, coverage records
   and retractions insert-only for the application database role.

### Failure cases

- F8.1 Unknown or other-tenant observation → `404`.
- F8.2 An UPDATE or DELETE by the application role on an insert-only table is
  rejected by PostgreSQL (verified by an integration test).

---

## Requirement 9: Security and limits

### Acceptance criteria

1. Every endpoint SHALL require an authenticated actor with a tenant. Upload,
   validate, commit, reject and retract SHALL require role `analyst` or
   `admin`. Reads SHALL require `viewer` or higher.
2. Tenant isolation SHALL be enforced in repositories and by PostgreSQL RLS.
3. Logs SHALL NOT contain cell values or file contents.
4. Cell values SHALL be stored as text and never evaluated.

### Failure cases

- F9.1 No or invalid credentials → `401`. Insufficient role → `403`.
- F9.2 A cross-tenant ID → `404`.

---

## Implementation notes (task 03, 2026-11-17)

Implemented as specified, with these additions and changes. Each is covered
by tests named in `tasks.md`.

- New row codes: `granularity_conflict` (daily vs line for one product and
  date, I-D12), `date_covered_by_other_batch`, `quantity_out_of_range`,
  `negative_price`, `unsupported_currency`; warning
  `revenue_price_mismatch`; info `zero_on_hand`, `blank_line_skipped`.
- New commit failure: `422 coverage_overlaps_other_data` when another active
  batch has sales on a claimed date (I-D13).
- New optional fields: `unit_price`, `currency` (sales). Money is stored in
  kobo; sub-kobo values are rejected.
- R3: upload is a raw body (`Content-Type: text/csv`), not multipart.
  F3.5 also reports `existing_state`.
- R7: entries also include `observation_count`, inventory evidence and a
  `censoring` flag. `quantity_base_qty` is a decimal string.
- NUL characters fail the file as `malformed_csv` (PostgreSQL text cannot
  store them).

Open decisions, deliberately not assumed: returns (D-10), transfers and
other stock movements (D-11), multi-store files (D-12), stockout inference
beyond same-day zero snapshots (D-13), row-level corrections (D-14). See
`docs/adr/0004-ingestion-pipeline.md`.

## Hardening notes (task 03A, 2026-11-18)

- **Limits** (R3, R4): the defaults are now 10,000 data rows and 10 MiB, chosen from
  measurements (ADR 0004). The earlier 500,000-row default was never measured and is
  withdrawn. A new file-level code `too_many_blank_lines` (default limit 10,000).
- **R4 (blank lines):** consecutive blank lines are one info issue per run
  (`blank_line_skipped` with `first_line`, `last_line`, `count`); runs beyond the first
  100 are one `blank_lines_summarized` issue. Blank lines are still not data rows, and
  the source bytes are unchanged.
- **R4 (numbers and dates):** a value that cannot be stored or converted exactly gives
  `quantity_out_of_range`, `excess_precision` or `invalid_datetime`, never a server
  error (I-D17).
- **R3, R4 (integrity):** before validation or commit the stored bytes are re-hashed;
  a mismatch is `500 source_file_integrity_failure` and nothing is written (I-D1).
- **R7:** `as_of` must be strictly earlier than the current time; omitted means the
  latest instant before now. It is a logical ingestion time (I-D11, ADR 0004).
