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

### Knowledge time (bitemporal reads) - clarified in task 03A

**Decision: `as_of` is a logical ingestion time, not the moment rows became
visible.**

- A batch's `recorded_at` (= `committed_at`, and a retraction's `recorded_at`) is
  read from the injected clock *while the commit holds the store's exclusive
  advisory lock*, and it is stored in the same transaction as the rows. The
  transaction ends, and the rows become visible to other transactions, later.
  So `recorded_at` is always earlier than visibility.
- The answer for `as_of = K` is: batches with `recorded_at <= K` that have no
  retraction with `recorded_at <= K` (I-D11).
- A reader takes the store's *shared* lock before reading. If a commit or
  retraction of that store is in flight, the reader waits for it (or fails with a
  retryable `409 transaction_conflict`, reason `lock_not_available`, after
  `db_lock_timeout_ms`). The unit of work is READ COMMITTED, so the statements
  after the wait get a fresh snapshot and see the finished commit.
- `K` must be **strictly earlier** than the reader's clock reading
  (`422 as_of_in_future` otherwise). A commit that starts after the read is
  stamped at or after the reader's `now`, so it cannot be selected by K and
  cannot change the answer. Omitting `as_of` means "the latest instant before
  now" (`now - 1 microsecond`), and the response reports the value used.
- Per store, `recorded_at` values are strictly increasing: if the clock has not
  advanced past the store's last commit or retraction (same microsecond, or the
  clock stepped backwards), the next value is `last + 1 microsecond`, and a
  warning is logged for a backwards step.

What this guarantees and what it does not:

| Property | Holds? |
|---|---|
| For a fixed K in the past, repeated queries return the same answer, forever | Yes (tested, including after later commits and retractions) |
| A read that overlaps a commit never returns a partial batch | Yes: it waits, or fails retryably |
| A read with K at or after a concurrent commit's `recorded_at` includes that commit | Yes (it waits for it) |
| A read with K before the commit's `recorded_at` excludes it | Yes |
| The ordering of `recorded_at` across **different stores** | No: locks and the monotonic rule are per store |
| Correctness if the clock runs backwards by more than the gap since the last commit *across several application instances* | Not guaranteed; the per-store `last + 1us` rule repairs ordering, but a reader on a fast clock can pick a K that a later, slow-clock commit is stamped before. Deployments must keep clock skew well below the interval between a read's K and the next commit (NTP; see risks) |

Tests: `tests/integration/test_temporal_consistency.py` (a read started while a
commit holds the exclusive lock; a lock timeout; the strict `as_of` rule;
stability after later commits and retractions; strictly increasing stamps with a
frozen and a backwards clock). Two mutations were run against the tests and
both are caught: removing the reader's shared lock, and allowing `as_of == now`.

## Storage

- Source files: `FilesystemObjectStore` under `MEMREDA_OBJECT_STORE_PATH`
  (default `var/objects`), key `<tenant_id>/<sha256>`. Written once: private
  temp file, fsync, mode 0400, atomic `link` (never replaces an object), then an
  fsync of the directory. Identical bytes for a tenant are
  stored once. An S3 adapter is pending (design D-8).
- Upload is a raw request body (`Content-Type: text/csv`), streamed to a
  staging file and hashed while it arrives; the size limit is enforced before
  anything is stored. This avoids adding `python-multipart`.
- Everything except `import_batch` is insert-only (privileges plus the
  append-only trigger). A trigger on `import_batch` allows only the documented
  state transitions and freezes identity columns and `committed_at`.

## Hardening decisions (task 03A, 2026-11-18)

| Area | Defect found | Decision |
|---|---|---|
| Decimals | A 39-digit integer, a revenue of 38+ digits, and a 17.6-digit quantity times a 12.6-digit factor raised `decimal.Inexact` (HTTP 500). `fits_quantity` used `normalize()`, which rounds to the ambient context. Year 1 and year 9999 timestamps raised `OverflowError`. | Representability is decided from digit structure (`significant_digits`), never from a context. Exact products use a 100-digit context (`EXACT_PRECISION`): two storable values (24 digits each) need 48. Out-of-range inputs get `quantity_out_of_range` / `excess_precision` / `invalid_datetime`. Money conversion and `abs` use no rounding operation. I-D17. |
| Blank lines | Every blank line became an in-memory `Issue` and a database row (400,000 blank lines: 74 MB buffered, 400,000 rows). | Consecutive blank lines form one run. At most 100 runs are itemized, further runs are one `blank_lines_summarized` issue, exact totals stay in the quality profile, and more than `ingest_max_blank_lines` (default 10,000) fails the file (`too_many_blank_lines`). The sink also flushes on blank-line issues. Source bytes are untouched. |
| Object store | Directories were created with the process umask (0755 in the reproduction), so other local users could list and read stored files. | Root, `.staging` and tenant directories are 0700, objects 0400, whatever the umask; symlinked directories are refused; objects are published with `link` and never replaced; the directory is fsynced. **These are accident guards, not immutability.** Anyone with write access to the volume can change a file, so validation and commit re-hash the stored bytes and fail with `source_file_integrity_failure` on a mismatch. |
| Identity | Receipt-line ids were joined with U+001F, and candidates were hashed as `"|"`-joined text, so `("a\x1fb","c")` and `("a","b\x1fc")` collided and valid rows were rejected as duplicates; hashed fields could imitate separators. | Line ids are JSON arrays; hashed candidates are JSON arrays with decimals in canonical plain form. Both are injective (I-D16), and the hash is identical across processes and `PYTHONHASHSEED` values (golden value pinned in a test). **Existing `validation_run.result_sha256` values from before 03A are in the old format.** Commit compares only against the run it reviewed, so any batch validated before this change must be validated again before it is committed. |
| Temporal | I-D11 was documented without saying what K means. | See "Knowledge time" above. |

## Synchronous ingestion limits (decision for D-3)

**Decision: keep validation and commit synchronous, with measured, lower limits.
Do not claim the previous 500,000-row limit was safe; it was never measured.** A
database-backed background job remains the design to adopt before raising the
limits (see "Open decisions").

Defaults now: `ingest_max_rows = 10,000` and `ingest_max_file_bytes = 10 MiB`
(columns 200, cell 4,096 characters and blank lines 10,000 unchanged). Raising a
limit needs a new measurement.

### Measurement procedure

`make measure-ingestion` (opt-in test `tests/integration/test_ingestion_measure.py`).
For each dataset kind and size it uploads one synthetic file through the HTTP
stack (in-process TestClient, no network), then times `validate` and `commit`
separately. Synthetic data only: 50 products; "daily" is one row per product per
day; "lines" is one row per receipt line with a line id and revenue.

Environment: Intel Core m5-6Y57 at 1.10 GHz (4 CPUs, 16 GB RAM, other
applications running), Python 3.12.3, PostgreSQL 16.15 in Docker on the same
host, filesystem object store on local disk. A single run per case; no warm-up.

### Results (seconds; ms per row in brackets)

| Kind | Rows | File | Validate | Commit |
|---|---|---|---|---|
| daily | 5,000 | 0.16 MiB | 3.9 (0.78) | 4.6 (0.91) |
| daily | 10,000 | 0.32 MiB | 7.8 (0.78) | 9.8 (0.98) |
| daily | 20,000 | 0.65 MiB | 18.2 (0.91) | 19.1 (0.96) |
| daily | 40,000 | 1.3 MiB | 30.6 (0.76) | 41.8 (1.05) |
| lines | 5,000 | 0.25 MiB | 5.1 (1.02) | 7.3 (1.46) |
| lines | 10,000 | 0.50 MiB | 11.3 (1.13) | 15.1 (1.51) |
| lines | 20,000 | 1.0 MiB | 20.2 (1.01) | 28.6 (1.43) |
| lines | 40,000 | 2.1 MiB | 41.0 (1.03) | 52.5 (1.31) |

Time is linear in rows (about 0.8-1.1 ms per row to validate and 0.9-1.5 ms per
row to commit). A separate run of the regression test at the 10,000-row default
(daily) took 13.8 s to validate and 23.3 s to commit, 1.4 to 2.4 times the table
for the same size, so run-to-run variation on this machine is large. Process peak
memory stayed between 106 and 118 MiB across all sizes (a process-wide maximum,
not per case). A pure `evaluate` of 20,000 rows (best of 3, two alternating runs) takes 0.47
ms per row at the previous commit and 0.56 ms per row now: the structural decimal
checks and the JSON encodings cost about 0.09 ms per row. The integrity re-hash of
the stored bytes is separate (one SHA-256 pass per validation or commit, not part of
that figure) and is small next to row parsing. Profiling shows the time is spread over Python-level parsing
(row building, `strptime`, decimal checks), not one hot spot, so no easy speed-up
was taken in this task.

### Why 10,000 rows

- At 10,000 rows, one step takes roughly 8-15 s typically and up to about 25 s
  at the slowest observed, on slow hardware. A 500,000-row file extrapolates to
  about 7-13 minutes per step on this machine (an extrapolation, not a
  measurement).
- No gateway or timeout has been chosen for deployment. 10,000 rows keeps each
  step well under the common 30 to 60 second request limits; 40,000 rows
  (30-52 s) does not.
- **Commit holds the store's exclusive lock for its whole duration** (it
  recomputes validation, then inserts). Other commits and `daily-sales` reads of
  the same store wait, and a read fails with a retryable 409 after
  `db_lock_timeout_ms` (default 5 s). With commits of 10-25 s, readers of that
  store can see these 409s. Raising the limits makes this worse, not better.
- A real retailer's daily export may well exceed 10,000 rows. That is a product
  question this repository cannot answer: no customer data exists.

## Open decisions (not assumed)

| ID | Question | Current behaviour |
|---|---|---|
| D-3 | Synchronous vs background validation and commit | **Synchronous with measured limits** (10,000 rows, 10 MiB). A background job table (validate/commit as queued work, `202 Accepted`, a worker in the same deployable) is the next step if real files need more, and would also shorten how long the store lock is held per request |
| D-17 | Where timeouts live once deployed (load balancer, ASGI server, DB statement timeout) | Not decided; the 10,000-row default assumes a 30-60 s request limit |
| D-18 | Clock skew across application instances (affects I-D11's precondition) | Assumed small (NTP). A database-assigned timestamp for `recorded_at` would remove the dependency, at the cost of the injectable clock in tests |
| D-9 | Personal data inside retained source files (NDPA) | Bytes retained unchanged; not mapped |
| D-10 | **Returns and refunds** | Negative quantities are rejected (`negative_quantity`); returns are never netted into sales. A signed `return_observation` type is needed |
| D-11 | **Transfers between stores, receipts, wastage** | Not supported; no stock-movement types exist |
| D-12 | **Multi-store files** | One store per batch, chosen at upload. A file containing several stores must be split before upload |
| D-13 | **Stockout inference** | Only direct evidence (zero on-hand snapshot on the same business date). Not inferred from zero sales, from sales gaps, or from snapshots on other days. Whether "on hand 0 at 21:00" censors the whole day is a modelling choice for forecasting |
| D-14 | Correction granularity | Whole-batch retraction only; no row-level supersession |
| D-15 | Catalog changes after import | Re-validation uses the current catalog snapshot; committed observations keep their resolved product |
| D-16 | Other formats (XLSX), encodings beyond utf-8/utf-8-sig/cp1252 | Not supported |
