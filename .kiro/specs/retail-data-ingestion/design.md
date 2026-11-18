# Design: Retail Data Ingestion

References: `requirements.md` (R1–R9, F*, W*), steering files, and invariants I-D1 to I-D11.

## 1. Overview

Ingestion is a four-step pipeline. Each step is stored durably and can be
inspected:

```
upload ──► parse ──► validate/canonicalize (dry run) ──► commit (human action)
 bytes      RawRows        RowIssues + candidate rows          observations
```

The pipeline's core is a set of **pure functions**: decoding, CSV parsing,
field parsing, row validation, and conflict classification. They take
explicit inputs (bytes, profile, a catalog snapshot, `today`) and return values.
A thin service layer handles persistence, transactions, and the Clock. This
lets the most error-prone code be property-tested without a database.

## 2. Module placement

```
backend/src/memreda/
  core/        clock.py ids.py decimal.py problems.py tenancy.py auth.py
  catalog/     api.py domain/ persistence/ http/
  ingestion/
    api.py                     # public: ObservationReader, BatchService DTOs
    domain/
      profile.py               # MappingProfileSpec (Pydantic), canonical JSON + hash
      decoding.py              # bytes -> text, encoding errors with offsets
      csv_reader.py            # text -> RawRecord(line_no, cells) | FileError
      fields.py                # parse_date, parse_datetime, parse_decimal, normalize_alias
      units.py                 # to_base_qty
      validation.py            # validate_rows(records, profile, catalog_snapshot, today) -> ValidationResult
      identity.py              # identity keys, in-file duplicates
      coverage.py              # coverage claim rules
      daily_sales.py           # fold observations + coverage -> DailySalesEntry[]
      issues.py                # IssueCode enum, Severity
    services/
      upload.py validate.py commit.py retract.py read.py
    ports.py                   # ObjectStore, repositories (Protocols)
    persistence/ tables.py repositories.py object_store_fs.py object_store_s3.py
    http/ routes.py schemas.py
```

`ingestion` imports `catalog.api` (to build a `CatalogSnapshot`) and `core`
only. Forecasting will import `ingestion.api.ObservationReader` only.

## 3. Data flow

```mermaid
sequenceDiagram
  actor A as Analyst
  participant H as HTTP
  participant U as UploadService
  participant OS as ObjectStore
  participant V as ValidateService
  participant C as CommitService
  participant DB as PostgreSQL
  A->>H: POST /import-batches (file, store_id, profile_id)
  H->>U: stream bytes (size-limited), hash
  U->>DB: find source_file by (tenant, sha256)
  U->>OS: put(key=tenant/sha256) if new
  U->>DB: insert source_file?, import_batch(uploaded)
  A->>H: POST /import-batches/{id}/validate
  H->>V: validate(batch_id)
  V->>OS: get bytes
  V->>V: decode → parse → (first run) persist raw rows
  V->>DB: CatalogSnapshot + active identity keys for store/date range
  V->>V: validate_rows (pure)
  V->>DB: insert row_issues(run n), update batch(validated, counts, run=n)
  A->>H: GET /import-batches/{id}/issues
  A->>H: POST /import-batches/{id}/commit {validation_run, accept_partial, coverage}
  H->>C: commit
  C->>DB: BEGIN; lock batch; advisory lock (tenant, store)
  C->>C: recompute candidates from raw rows + profile (pure, deterministic)
  C->>DB: re-check conflicts; insert observations, coverage; batch→committed; COMMIT
```

At commit, canonical rows are **recomputed** from the stored RawRows using
the same pure function and the same catalog snapshot rules. They are not
cached from validation. If the result differs from the reviewed validation
run (for example, an alias was added in between), commit fails with
`stale_validation_run`. To detect this, the validation run stores a
`result_sha256` over the ordered accepted-row canonical values, and commit
compares it.

## 4. Validation rules

### 4.1 Decoding

- Supported encodings: `utf-8`, `utf-8-sig` (BOM stripped), `cp1252`.
- Decoding is strict. The first undecodable byte gives `encoding_error` with
  its byte offset, and the batch fails (F4.1).
- Line endings `\n`, `\r\n`, and `\r` are accepted.

### 4.2 CSV structure

- Use the Python `csv` module with the profile's `delimiter` and `quotechar`,
  `strict=True`.
- `header_row` is 1-based. Rows before it are ignored. The rows ignored and
  their count are recorded on the batch.
- Header names are compared after trimming whitespace. Matching is
  case-sensitive by default; `header_case_insensitive: true` is optional.
- A fully empty line (all cells empty) is skipped and recorded as an `info`
  issue `blank_line_skipped`. It is not a data row.
- Limits per §Configurable limits in requirements. Exceeding them gives a file-level failure.

### 4.3 Field parsing (pure, in `fields.py`)

| Field | Rule |
|---|---|
| Any | Trim leading and trailing whitespace before parsing. If trimming changed the value, add `whitespace_trimmed` (info). The raw value is kept untouched. |
| Date | `datetime.strptime(value, profile.date_format).date()`. The format must contain a 4-digit `%Y` or an explicit `%y`, plus `%m` (or `%b`/`%B`) and `%d`. No fallback formats. |
| Datetime | `strptime` with `profile.datetime_format`. If the format has `%z`, convert to the store timezone. Otherwise attach the store timezone with `zoneinfo`. Times that are nonexistent or ambiguous in that timezone (DST gaps or folds) give `ambiguous_local_time`. |
| Decimal | Strip the configured `strip_tokens` (for example `₦`, `NGN`) once, then remove thousands separators, which are only valid in groups of 3 digits. Then map the decimal separator to `.`. Accept only the regex `^[+-]?[0-9]+(\.[0-9]+)?$` (ASCII digits: `\d` would also accept non-ASCII digits such as `١٢`, which `Decimal` parses). Use `core.decimal.parse_strict_decimal`. Parse with `Decimal`. Anything else is `invalid_number`. |
| Quantity | A Decimal ≥ 0 (`negative_quantity`) with ≤ `MAX_QTY_DECIMALS` fractional digits (`excess_precision`). |
| Revenue | A Decimal ≥ 0 in major units, converted to minor units by `× 100`. It must be an integer after conversion, otherwise `excess_precision`. Stored as `bigint`. |

### 4.4 Unit conversion (`units.py`)

`to_base_qty(qty, unit, product, conversions) -> Decimal | IssueCode`:
- If `unit` is null or equals `product.base_unit`, the factor is 1.
- Else look up `(product_id, normalize_unit(unit))`. If none exists, the result is `unknown_unit`.
- `base_qty = qty × factor` is exact in Decimal with sufficient context
  precision (`prec=38`). If the result has more than 6 decimal places, the
  result is `excess_precision`.
- If `product.base_unit == "each"` and `base_qty` is not an integer, the
  result is `non_integer_discrete_quantity`.

### 4.5 Product resolution

Profile `product_match`:
- `{by: "code", source_system}`: look up the alias
  `(tenant, source_system, code, normalize(value))`. If none exists, fall
  back to an exact `product.sku == value` match (after trimming).
- `{by: "name", source_system}`: alias lookup only. There is no fuzzy matching.
- If the alias and the SKU fallback resolve to **different** products, the result is
  `ambiguous_product`. If nothing matches, the result is `unknown_product`.

### 4.6 Normalization of alias values

`normalize(s) = collapse_whitespace(unicodedata.normalize("NFKC", s).casefold()).strip()`.
This function is idempotent; a property test checks this.

### 4.7 Business date and future check

- `sales_daily`: `business_date` is the parsed date.
- `sales_lines`: `business_date = sold_at.astimezone(store_tz).date()`.
- `inventory_snapshot`: `observed_at` is the parsed datetime, or the parsed
  date combined with `snapshot_time_of_day` in the store tz.
  `business_date` is the local date of that instant.
- `today = clock.now().astimezone(store_tz).date()`. A row with
  `business_date > today` gives `future_date`.

### 4.8 Identity keys and conflicts

| Dataset | Identity key |
|---|---|
| `sales_daily` | `(store_id, product_id, business_date)` |
| `sales_lines` with `line_id` | `(store_id, business_date, line_id)`. `line_id` is the mapped columns joined with `\x1f`. |
| `sales_lines` without `line_id` | none. Overlap is checked at batch level instead (F4.17). |
| `inventory_snapshot` | `(store_id, product_id, observed_at)` |

- Rows that would otherwise be accepted and share a key within the file all
  receive `duplicate_identity_in_file`. Every row in the group is rejected;
  none is preferred over another.
- A key that matches an active observation from another batch (as of now)
  gives `conflicts_with_committed`, with the other `batch_id` in the issue
  details.
- **Cross-granularity conflict:** a `sales_lines` row conflicts with any
  active `sales_daily` observation for the same `(store_id, product_id,
  business_date)`, and vice versa. Otherwise daily and line data for the same
  day would be summed twice.
- Only rows without key-related errors are used in the conflict check.

### 4.9 Coverage claims (`coverage.py`), checked at commit

A claim `[start, end]` is valid when all of these hold:
1. The dataset kind is `sales_daily` or `sales_lines`.
2. `start ≤ end ≤ today`, and `(end − start).days + 1 ≤ MAX_COVERAGE_DAYS`.
3. No rejected row has a business date in `[start, end]`.
4. Every rejected row has a determinable business date. Otherwise the
   rejected rows' dates are unknown, and any claim is refused.
5. No active coverage record for the store overlaps `[start, end]`.

Dates in the claim with no rows at all are allowed, for example when the
store was closed. They produce an `info` issue `coverage_date_without_rows`
on the commit result.

### 4.10 Issue catalogue

`IssueCode` is a closed `StrEnum`. Every code in requirements F4.*, W4.* and
F5.* has exactly one entry, with a fixed severity. Design-only info codes (`blank_line_skipped`,
`coverage_date_without_rows`) are also included. A unit test checks that
every code in requirements.md is present in the enum.

## 5. Schemas

### 5.1 Mapping profile spec (Pydantic, `extra="forbid"`, frozen)

```python
class FileFormat(BaseModel):
    format: Literal["csv"] = "csv"
    encoding: Literal["utf-8", "utf-8-sig", "cp1252"]
    delimiter: str = Field(min_length=1, max_length=1)
    quotechar: str = Field(default='"', min_length=1, max_length=1)
    header_row: PositiveInt = 1
    header_case_insensitive: bool = False

class NumberFormat(BaseModel):
    decimal_separator: Literal[".", ","] = "."
    thousands_separator: Literal[",", ".", " ", ""] = ","
    strip_tokens: tuple[str, ...] = ()        # e.g. ("₦", "NGN")

class ColumnRef(BaseModel):
    source_column: str | None = None
    constant: str | None = None                # exactly one of the two

class ProductMatch(BaseModel):
    by: Literal["code", "name"]
    source_system: str = Field(min_length=1, max_length=64)

class MappingProfileSpec(BaseModel):
    dataset_kind: Literal["sales_daily", "sales_lines", "inventory_snapshot"]
    file: FileFormat
    columns: dict[CanonicalField, ColumnRef]
    line_id_columns: tuple[str, ...] = ()      # sales_lines only
    date_format: str | None = None
    datetime_format: str | None = None
    snapshot_time_of_day: time | None = None   # inventory with date-only
    number: NumberFormat
    product_match: ProductMatch
    currency: Literal["NGN"] = "NGN"
```

Required canonical fields:

| Kind | Required | Optional |
|---|---|---|
| `sales_daily` | `business_date`, `product_ref`, `quantity` | `unit`, `revenue` |
| `sales_lines` | `sold_at`, `product_ref`, `quantity` | `unit`, `revenue` |
| `inventory_snapshot` | (`observed_at`) or (`business_date` + `snapshot_time_of_day`), `product_ref`, `on_hand_quantity` | `unit` |

Canonical JSON uses sorted keys, no insignificant whitespace, and UTF-8.
`spec_sha256 = sha256(canonical_json)`.

### 5.2 PostgreSQL (schemas `core`, `catalog`, `ingestion`)

All tables have `tenant_id uuid NOT NULL` and RLS on
`tenant_id = current_setting('app.tenant_id')::uuid`. Timestamps are
`timestamptz`. `I/O` marks insert-only for the app role (no UPDATE or DELETE grant).

```sql
-- core
core.tenant(id uuid PK, name text NOT NULL, created_at timestamptz NOT NULL)

-- catalog
catalog.store(id uuid PK, tenant_id, code text, name text, timezone text NOT NULL,
  created_at, UNIQUE(tenant_id, code))
catalog.product(id uuid PK, tenant_id, sku text, name text, base_unit text NOT NULL,
  created_at, UNIQUE(tenant_id, sku))
catalog.unit_conversion(id uuid PK, tenant_id, product_id FK, unit text,
  factor numeric(24,6) NOT NULL CHECK (factor > 0), created_at,
  UNIQUE(product_id, unit))
catalog.product_alias(id uuid PK, tenant_id, product_id FK, source_system text,
  kind text CHECK (kind IN ('code','name')), value_normalized text, value_original text,
  created_at, UNIQUE(tenant_id, source_system, kind, value_normalized))

-- ingestion
ingestion.source_file  -- I/O
  (id uuid PK, tenant_id, content_sha256 char(64), byte_size bigint CHECK (byte_size > 0),
   media_type text, original_filename text, storage_key text, uploaded_by text,
   uploaded_at timestamptz, UNIQUE(tenant_id, content_sha256))
ingestion.mapping_profile  -- I/O
  (id uuid PK, tenant_id, name text, version int CHECK (version >= 1),
   dataset_kind text, spec jsonb, spec_sha256 char(64), created_by, created_at,
   UNIQUE(tenant_id, name, version))
ingestion.import_batch  -- mutable workflow state only
  (id uuid PK, tenant_id, store_id FK, source_file_id FK, profile_id FK,
   state text CHECK (state IN ('uploaded','validated','committed','rejected','retracted','failed')),
   validation_run int NOT NULL DEFAULT 0, validation_result_sha256 char(64),
   rows_total int, rows_accepted int, rows_warned int, rows_rejected int,
   min_business_date date, max_business_date date,
   failure_code text, created_by, created_at, validated_at,
   committed_by, committed_at, updated_at)
  UNIQUE INDEX one_live_batch ON (tenant_id, store_id, source_file_id, profile_id)
    WHERE state IN ('uploaded','validated','committed')        -- I-D7
ingestion.raw_row  -- I/O
  (id uuid PK, tenant_id, batch_id FK, line_number int, cells text[] NOT NULL,
   UNIQUE(batch_id, line_number))
ingestion.row_issue
  (id uuid PK, tenant_id, batch_id FK, validation_run int, raw_row_id uuid NULL,
   line_number int NULL, column_name text NULL, code text, severity text
   CHECK (severity IN ('error','warning','info')), raw_value text NULL,
   message text, details jsonb)
ingestion.sales_observation  -- I/O
  (id uuid PK, tenant_id, store_id, product_id, batch_id FK, raw_row_id FK UNIQUE,
   business_date date NOT NULL, sold_at timestamptz NULL, line_id text NULL,
   source_quantity numeric(24,6), source_unit text NULL,
   quantity_base_qty numeric(24,6) NOT NULL CHECK (quantity_base_qty >= 0),
   revenue_minor bigint NULL CHECK (revenue_minor >= 0), currency char(3),
   granularity text CHECK (granularity IN ('daily','line')),
   value_kind text NOT NULL DEFAULT 'observed' CHECK (value_kind = 'observed'),
   recorded_at timestamptz NOT NULL)
  INDEX (tenant_id, store_id, product_id, business_date)
ingestion.inventory_snapshot  -- I/O
  (id uuid PK, tenant_id, store_id, product_id, batch_id FK, raw_row_id FK UNIQUE,
   observed_at timestamptz NOT NULL, business_date date NOT NULL,
   source_quantity numeric(24,6), source_unit text NULL,
   on_hand_base_qty numeric(24,6) NOT NULL CHECK (on_hand_base_qty >= 0),
   value_kind text NOT NULL DEFAULT 'observed' CHECK (value_kind = 'observed'),
   recorded_at timestamptz NOT NULL)
ingestion.coverage_record  -- I/O
  (id uuid PK, tenant_id, store_id, batch_id FK, scope text CHECK (scope = 'all_products'),
   start_date date, end_date date, CHECK (start_date <= end_date), recorded_at)
ingestion.batch_retraction  -- I/O
  (id uuid PK, tenant_id, batch_id FK UNIQUE, reason text CHECK (length(reason) > 0),
   retracted_by text, recorded_at timestamptz)
```

`raw_row_id UNIQUE` on observations enforces that each row produces at most
one observation (I-D3, I-D4). `value_kind` is fixed by a CHECK
constraint (I-D6). Uniqueness of the identity key across active batches
cannot be a plain unique index, because retracted batches must remain. It is
enforced by the commit-time check under an advisory lock (§6.3).

### 5.3 Active-as-of predicate (shared SQL)

```sql
b.state IN ('committed','retracted')
AND b.committed_at <= :k
AND NOT EXISTS (SELECT 1 FROM ingestion.batch_retraction r
                WHERE r.batch_id = b.id AND r.recorded_at <= :k)
```

### 5.4 HTTP API (`/api/v1`, JSON, errors as `application/problem+json`)

| Method & path | Body / query | Success |
|---|---|---|
| `POST /stores` | `{code, name, timezone?}` | 201 Store |
| `POST /products` | `{sku, name, base_unit}` | 201 Product |
| `POST /products/{id}/unit-conversions` | `{unit, factor: "24"}` (decimal as string) | 201 |
| `POST /products/{id}/aliases` | `{source_system, kind, value}` | 201 |
| `POST /mapping-profiles` | `{name, spec: MappingProfileSpec}` | 201 `{id, name, version, spec_sha256}` |
| `GET /mapping-profiles/{id}` | | 200 |
| `POST /import-batches` | multipart: `file`, `store_id`, `profile_id` | 201 Batch |
| `GET /import-batches/{id}` | | 200 Batch (state, counts, run, dates) |
| `POST /import-batches/{id}/validate` | | 200 Batch |
| `GET /import-batches/{id}/issues` | `severity?, code?, cursor?, limit≤1000` | 200 page of issues for the latest run |
| `POST /import-batches/{id}/commit` | `{validation_run, accept_partial, coverage?: {start_date, end_date}}` | 200 `{batch, observations_created, coverage_record_id?, infos[]}` |
| `POST /import-batches/{id}/reject` | | 200 Batch |
| `POST /import-batches/{id}/retract` | `{reason}` | 200 Batch |
| `GET /observations/{id}/trace` | | 200 `{observation, raw_row, batch, profile, source_file_sha256}` |
| `GET /daily-sales` | `store_id, product_id (repeatable, ≤100), from, to, as_of?` | 200 `{as_of, entries: [{product_id, business_date, status, quantity_base_qty, value_kind, batch_ids}]}` |

Decimal quantities are serialized as JSON **strings** to avoid float loss.

### 5.5 Public Python API for other modules (`ingestion/api.py`)

```python
class DailySalesStatus(StrEnum): OBSERVED = "observed"; OBSERVED_ZERO = "observed_zero"; MISSING = "missing"

@dataclass(frozen=True)
class DailySalesEntry:
    product_id: UUID; business_date: date; status: DailySalesStatus
    quantity_base_qty: Decimal | None      # None iff MISSING
    value_kind: Literal["observed", "derived"] | None
    batch_ids: tuple[UUID, ...]

class ObservationReader(Protocol):
    def daily_sales(self, tenant: TenantId, store_id: UUID, product_ids: Sequence[UUID],
                    start: date, end: date, as_of: datetime) -> list[DailySalesEntry]: ...
```

`as_of` is **required** in the Python API, so callers cannot omit their
knowledge cutoff. Only the HTTP layer defaults it to the current Clock time.

## 6. Batch lifecycle and concurrency

### 6.1 State machine

```mermaid
stateDiagram-v2
  [*] --> uploaded
  uploaded --> validated: validate ok
  uploaded --> failed: file-level error
  validated --> validated: re-validate
  validated --> failed: file-level error (should not occur; defensive)
  uploaded --> rejected
  validated --> rejected
  validated --> committed: commit
  committed --> retracted: retract
```

`failed`, `rejected`, and `retracted` are terminal. Each transition is a
single `UPDATE ... WHERE id = :id AND state = :expected`. Zero affected rows
gives `409 invalid_batch_state`.

### 6.2 Raw rows

RawRows are written once, on the first successful parse, in the same
transaction as the `validated` transition. Later runs reuse them. Because the
file bytes and profile are immutable, parsing is deterministic.

### 6.3 Commit

1. `BEGIN` (READ COMMITTED). `SELECT ... FOR UPDATE` on the batch, then check
   the state and `validation_run`.
2. `pg_advisory_xact_lock(hash(tenant_id, store_id))` serializes commits and
   retractions per store.
3. Recompute the validation result from the RawRows. Compare it with
   `validation_result_sha256`.
4. Run the conflict check and coverage checks against current active data.
5. `now = clock.now()`. Bulk-insert observations (`COPY` or
   `executemany`) with `recorded_at = now`. Insert coverage. Update the batch
   with `committed_at = now`.
6. `COMMIT`. Any exception rolls everything back (F5.8).

## 7. Error handling

| Class | Where reported | Batch effect | HTTP |
|---|---|---|---|
| Request validation | Response | none | 422 problem |
| Auth | Response | none | 401/403 |
| Not found / other tenant | Response | none | 404 |
| State conflict | Response | none | 409 |
| Upload limits | Response | none, nothing stored | 413/415/422 |
| Object store unavailable | Response | none (store bytes first, then insert rows; an orphan object is harmless because its key is content-addressed) | 503 |
| File-level parse error | `batch.failure_code` + one issue | → `failed` | 200 with the batch in `failed` |
| Row-level issue | `row_issue` | → `validated` | 200 |
| Commit-time rule violation | Response | stays `validated` | 409/422 |
| Unexpected exception | Logged with `batch_id` and correlation ID, no cell values | unchanged (rollback) | 500 problem with `correlation_id` |

The problem document has the shape `{type, title, status, code, detail, instance,
correlation_id, ...extensions}`. `code` is stable and machine-readable.

## 8. Testing strategy

| Area | Kind | Invariants / requirements |
|---|---|---|
| `fields`, `units`, `normalize` | Hypothesis | I-D8, I-D9, R4.4–4.6 |
| `csv_reader` round trip: generate cells, write CSV, parse, compare | Hypothesis | I-D2 |
| `validate_rows`: accepted + rejected = total; each accepted row yields exactly one candidate | Hypothesis | I-D4 |
| `daily_sales` fold: missing vs zero; sums | Hypothesis | I-D5, I-D10 |
| Upload/hash/storage | Integration | I-D1, I-D7 |
| Commit atomicity (inject a failure mid-insert) | Integration | F5.8 |
| Concurrent commits of conflicting batches (two connections) | Integration | F5.7 |
| As-of before/after retraction | Integration | I-D11 |
| Insert-only grants | Integration | R8.2 |
| RLS cross-tenant | Integration | R9.2 |
| Each F*/W* code is reachable | Acceptance (synthetic CSVs) | R4, R5 |

## 9. Design decisions

| ID | Decision | Alternatives | Status |
|---|---|---|---|
| D-1 | CSV only in v1 | XLSX via openpyxl (more attack surface, cell typing ambiguity) | Proposed; revisit with real retailer exports |
| D-2 | One store per batch | Store column in file | Proposed |
| D-3 | Validation runs synchronously in the request, within the limits | DB-backed job queue + worker entrypoint in the same deployable | **Decided in task 03A: synchronous with measured limits** (10,000 rows, 10 MiB; ADR 0004). The 500k-row limit was never measured and is withdrawn. A job table is the next step before raising the limits |
| D-4 | Correction = retract the whole batch + re-import | Row-level supersession | Proposed. Simple and bitemporally clean |
| D-5 | Duplicate rows on an identity key are all rejected | Keep first/last, or sum | Proposed. Any choice other than rejection invents a rule the source did not state |
| D-6 | Raw cells in `text[]` in PostgreSQL | Keep only the file in object storage and re-parse on demand | Proposed. Simple traceability queries |
| D-7 | Dev/test authentication stub (signed header) behind `MEMREDA_ENV in {dev,test}` | Real IdP now | Proposed. The IdP is undecided (Cognito candidate) |
| D-8 | Object storage via an `ObjectStore` port: local filesystem adapter (dev/test), S3 adapter (prod) | Bytes in PostgreSQL `bytea` | Proposed |
| D-9 | Personal data columns in source files are not mapped, but remain in the retained source bytes | Strip columns before storage (breaks I-D1) | **Open.** Needs a retention and NDPA decision |

## 10. Implementation record (task 03)

Final schemas, codes and endpoints are in `docs/data-contracts.md` and
`docs/api-v1.md`; decisions are in ADR 0003 (catalog, tenancy) and ADR 0004
(pipeline, semantics, measurements, open decisions D-10 to D-16). Where this
design and the ADRs differ, the ADRs describe what is implemented:

- §3: commit recomputes and compares `result_sha256` after inserting; a
  mismatch raises and the transaction rolls everything back.
- §4.8: daily/line conflicts use the separate code `granularity_conflict`.
- §5.2: added `ingestion.validation_run`; `row_issue` is keyed by
  `(batch_id, run_number, ordinal)`; raw row ids are `uuid5(batch, line)`;
  `import_batch` is guarded by a transition trigger; observations reference
  their batch and store through one composite key.
- §5.4: upload is a raw body with query parameters.
- §6.3: knowledge times are strictly increasing per store; reads take a
  shared per-store advisory lock.

## 11. Hardening record (task 03A)

Decisions and measurements: ADR 0004 ("Hardening decisions", "Synchronous ingestion
limits"). Changes to this design: §4.3 numbers are parsed with structural checks and a
100-digit exact context; §4.2 blank lines are aggregated into runs; §4.8 line ids are
JSON arrays (not U+001F-joined) and the hashed candidate encoding is JSON; §5.4 the
daily-sales `as_of` is strictly earlier than now; the object store uses 0700/0400
permissions and commit and validate re-hash the stored bytes.
