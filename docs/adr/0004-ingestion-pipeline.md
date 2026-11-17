# ADR 0004: Ingestion pipeline, observation semantics and stock evidence

- Status: Accepted
- Date: 2026-11-17
- Related: `.kiro/specs/retail-data-ingestion/`, invariants I-D1–I-D15

## Pipeline

```
upload (stream, hash, store bytes)          -> batch: uploaded
validate (parse, store raw rows once,       -> batch: validated | failed
          issues + quality profile per run)
commit (human action, one transaction)      -> batch: committed
retract (reason, one transaction)           -> batch: retracted
reject                                      -> batch: rejected
```

The validation pipeline (`ingestion.domain.validation.evaluate`) is pure and
deterministic. It streams the stored file twice: pass 1 parses every row and
collects identity keys and the date range; pass 2 classifies each row against
in-file duplicates and currently committed data, and emits one outcome per row.

**Commit recomputes.** Commit takes an exclusive per-store advisory lock,
re-runs the pipeline over the stored bytes, inserts the accepted rows in
chunks, and then compares the result hash with the validation run the analyst
reviewed. If anything changed (a competing commit, a new alias) it raises,
which rolls back every inserted observation: `409 conflicts_with_committed`
if new conflict codes appeared, otherwise `409 stale_validation_run`.

## Observation semantics (mandatory rules)

| Rule | Mechanism |
|---|---|
| Missing is never zero | `GET /daily-sales` returns `missing` with `quantity_base_qty: null` unless a row or a coverage claim exists |
| Observed zero needs a source claim | `observed_zero` only inside an active `coverage_record`; explicit `0` rows are `observed` with quantity 0 |
| Sales ≠ demand | Only sales quantities are stored or returned. No field, table or endpoint is called demand |
| Stockouts identified, not inferred | `censoring` per day: `possibly_censored` iff an active snapshot that day shows 0 on hand; `no_stockout_observed`; `no_inventory_evidence`. No demand is estimated |
| No daily/line double counting | A daily row conflicts with committed lines for the same store, product and date, and vice versa (`granularity_conflict`) |
| Ambiguous duplicates rejected | Every row sharing an identity key in a file is rejected (`duplicate_identity_in_file`); none is chosen |
| Rejected dates are not complete | Coverage is refused if any rejected row falls in the range, or any rejected row has no readable date |
| Raw preserved, provenance labelled | Source bytes immutable; raw cells stored as `text[]`; observations carry `value_kind = observed`; daily sums of lines are reported as `derived` |
| Exact arithmetic | `Decimal` with Inexact trapped; money in integer kobo; no rounding (ADR 0003) |
| Business date and knowledge time | Each observation stores `business_date` (store-local) and `recorded_at` = the batch's commit time |

### Identity keys

| Dataset | Key |
|---|---|
| `sales_daily` | `(store, product, business_date)` |
| `sales_lines` with `line_id_columns` | `(store, business_date, line_id)` |
| `sales_lines` without line ids | none; any committed lines on the same date conflict (`overlapping_unidentified_lines`), because a duplicate cannot be told apart from a repeat sale |
| `inventory_snapshot` | `(store, product, observed_at)` |

### Coverage

A coverage claim states that a sales file reports *every* sale of *every*
product at the store on `[start, end]`. Besides the rejected-row rules it is
refused when it overlaps another active claim (`coverage_overlap`) or when
another active batch has sales on those dates (`coverage_overlaps_other_data`),
since the claimed file is then not the complete record. Rows on dates already
covered by another batch are rejected (`date_covered_by_other_batch`).

### Knowledge time (bitemporal reads)

`recorded_at` and retraction times are strictly increasing per store: if the
clock has not advanced past the store's last commit or retraction, the next
one is stamped 1 µs later. Reads take a shared per-store advisory lock, so an
in-flight commit is either fully visible or not at all. Together these make
`daily_sales(as_of=K)` stable once K has passed (I-D11, tested).

## Storage

- Source files: `FilesystemObjectStore` under `MEMREDA_OBJECT_STORE_PATH`
  (default `var/objects`), key `<tenant_id>/<sha256>`, written once via
  temp file, fsync, atomic rename, mode 0444. Identical bytes for a tenant are
  stored once. An S3 adapter is pending (design D-8).
- Upload is a raw request body (`Content-Type: text/csv`), streamed to a
  staging file and hashed while it arrives; the size limit is enforced before
  anything is stored. This avoids adding `python-multipart`.
- Everything except `import_batch` is insert-only (privileges plus the
  append-only trigger). A trigger on `import_batch` allows only the documented
  state transitions and freezes identity columns and `committed_at`.

## Measured performance (synthetic data, this development machine)

Not a performance claim; recorded to inform design decision D-3.

| Case | Result |
|---|---|
| 20,000 daily rows, 50 products, via HTTP TestClient against local PostgreSQL 16 | validate 10.4 s, commit 11.9 s |
| Pipeline peak memory, lines without ids, 1k vs 8k rows | flat (test asserts < 1.5× + 512 KiB) |
| Pipeline peak memory, keyed lines, 8k rows | < 1 KB per row (one identity key per row) |

At these rates a 500,000-row file (the configured limit) would take on the
order of minutes per step, beyond typical request timeouts. **D-3 is
therefore not resolved by this ADR**: either lower `MEMREDA_INGEST_MAX_ROWS`
for synchronous use, or move validate/commit to a background job table.

## Open decisions (not assumed)

| ID | Question | Current behaviour |
|---|---|---|
| D-3 | Synchronous vs background validation and commit | Synchronous; see measurements above |
| D-9 | Personal data inside retained source files (NDPA) | Bytes retained unchanged; not mapped |
| D-10 | **Returns and refunds** | Negative quantities are rejected (`negative_quantity`); returns are never netted into sales. A signed `return_observation` type is needed |
| D-11 | **Transfers between stores, receipts, wastage** | Not supported; no stock-movement types exist |
| D-12 | **Multi-store files** | One store per batch, chosen at upload. A file containing several stores must be split before upload |
| D-13 | **Stockout inference** | Only direct evidence (zero on-hand snapshot on the same business date). Not inferred from zero sales, from sales gaps, or from snapshots on other days. Whether "on hand 0 at 21:00" censors the whole day is a modelling choice for forecasting |
| D-14 | Correction granularity | Whole-batch retraction only; no row-level supersession |
| D-15 | Catalog changes after import | Re-validation uses the current catalog snapshot; committed observations keep their resolved product |
| D-16 | Other formats (XLSX), encodings beyond utf-8/utf-8-sig/cp1252 | Not supported |
