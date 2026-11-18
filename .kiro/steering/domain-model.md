# Domain Model

This file defines the ubiquitous language. Use these names in code, APIs, and
the UI. If a concept is missing, add it here before using it.

## Tenancy

- **Tenant**: a retail business (one customer account), a row in
  `core.tenant`. Every other row carries `tenant_id` with a foreign key to it,
  and references between tenant rows use composite `(tenant_id, id)` keys
  (ADR 0003). All queries are tenant-scoped. Tenants are provisioned by an
  operator command, not over HTTP.
- **Store**: a physical selling location belonging to a tenant. It has an IANA
  `timezone`, defaulting to `Africa/Lagos`.

## Catalog

- **Product**: a sellable item owned by a tenant, identified by `product_id`.
  It has a `base_unit`, the smallest unit sold, such as `each`, `kg`, or `litre`.
- **ProductAlias**: maps a source identifier (`source_system`, `external_code`
  or a normalized `external_name`) to a `product_id`. One product can have many
  aliases. An alias resolves to at most one product at any time.
- **UnitOfMeasure** / **UnitConversion**: a per-product conversion such as
  `carton = 24 each`. The factor is an exact `Decimal` greater than 0.
- **Supplier**, **SupplierProductTerms**: pack size in base units, minimum
  order quantity in packs (MOQ), pack cost in kobo, lead time as a
  `[min, max]` range of days, and an inclusive validity window. Windows for one
  supplier-product never overlap. Used later by optimization. (A lead-time
  *distribution* is not stored yet; only the range.)
- Catalog rows are insert-only in v1 (open decision C-1, ADR 0003).

## Ingestion (spec: `retail-data-ingestion`)

- **SourceFile**: an uploaded file, stored immutably byte-for-byte.
  It is identified by `content_sha256`.
- **MappingProfile**: a versioned description of how one source format's
  columns map to canonical fields, including date format, decimal separator,
  and units. Profiles are immutable; editing one creates a new version.
- **ImportBatch**: one attempt to import one SourceFile with one MappingProfile
  version. It has a state machine (see the ingestion design).
- **RawRow**: one source row as originally read. It stores the values as text
  and is never altered.
- **RowIssue**: a validation finding for a raw row or field. Severity is
  `error` (row rejected), `warning` (row accepted, flagged), or `info`.
- **SalesObservation**: the units of a product sold at a store over an
  observation period, with optional revenue. It is always traceable to a RawRow.
- **InventorySnapshot**: the on-hand quantity of a product at a store at an
  instant, as counted or reported.
- **CoverageRecord**: states which (store, all products, date range) a batch
  claims to fully report. This is how *zero sales* is distinguished from *no
  data*. Per-product coverage is not supported yet.
- **ValidationRun**: one numbered run of validation over a batch's stored
  bytes: counts, issues, a `result_sha256` of the canonical accepted rows, and
  a **QualityProfile** (counts per code, rejected dates, totals). Commit names
  the run the analyst reviewed.
- **BatchRetraction**: withdraws a committed batch from knowledge times at or
  after its `recorded_at`. Nothing is deleted.
- **Knowledge time**: `recorded_at` of an observation = `committed_at` of its
  batch; strictly increasing per store. It is a *logical ingestion time*
  stamped under the store's exclusive lock; the rows become visible to other
  transactions slightly later, when the transaction ends.
- **as_of** (`K`): a knowledge time chosen by a reader. The answer for K is the
  set of batches with `recorded_at <= K` that are not retracted at or before K.
  K must be strictly earlier than the reader's clock reading. If omitted it is
  the latest instant before now, and the response states it.
- **Blank line run**: consecutive empty lines in a source file. Blank lines are
  not RawRows; they are summarized (first and last line, count) in at most 100
  itemized issues plus one summary issue, with exact totals in the QualityProfile.

## Value provenance

Every quantitative value carries one of these provenance labels:

| `value_kind` | Meaning |
|---|---|
| `observed` | Taken directly from source data, possibly after deterministic unit conversion. |
| `derived` | A deterministic function of observed values only, for example a daily total computed from transactions. |
| `estimated` | Produced by a statistical model or imputation. Always stored separately from observations, never in observation tables. |

Ingestion only produces `observed` and `derived` values.

## Observation semantics

For a given (store, product, business_date):

- **observed_sale(q)**: an observation exists with quantity `q >= 0`.
- **observed_zero**: no sales row exists **and** a CoverageRecord covers the
  date. This is a true zero.
- **missing**: no sales row exists and no coverage covers the date. The value
  is unknown. It is not zero.
- **censoring flag** (per day): `possibly_censored` when an active inventory
  snapshot on that business date shows 0 on hand; `no_stockout_observed` when
  snapshots exist and none is 0; `no_inventory_evidence` otherwise. Sales on a
  possibly censored day may be a lower bound on demand. Nothing is inferred
  beyond that (open decision D-13, ADR 0004).
- **granularity**: a sales observation is a `daily` total or a receipt
  `line`. The two never coexist for one store, product and date (I-D12).

**Demand** is never observed directly. Sales are an observation of demand,
possibly censored.

## Forecasting and evaluation (future specs)

- **ForecastRun**: a model config, an `as_of` knowledge cutoff, a forecast
  origin, a horizon, a seed, and reproducibility metadata.
- **ForecastDistribution**: for each (store, product, target_date), a
  predictive distribution stored as a set of quantiles (minimum 0.05, 0.25,
  0.5, 0.75, 0.95) and optionally samples. Point forecasts are derived from it,
  never stored alone.
- **Backtest**: a set of rolling-origin ForecastRuns plus the metrics computed
  against later-observed actuals.

## Simulation and optimization (future specs)

- **InventoryPolicy**: a candidate replenishment rule or order plan.
- **SimulationRun**: sampled demand paths and lead times, giving distributions
  of stockouts, fill rate, ending stock, holding cost, and waste.
- **ReplenishmentProblem**: decision variables, objective, and a named
  **ConstraintSet** (budget, MOQ, pack multiples, shelf or storage capacity,
  supplier calendars).
- **Solution**: order quantities, solver status, objective value, binding
  constraints, and solver parameters.

## Recommendation and ledger (future specs)

- **Recommendation**: a proposed order plan plus an explanation (forecast
  quantiles, simulated outcomes, binding constraints, data-quality caveats).
  States: `proposed → approved | rejected | modified_and_approved | expired`.
- **Decision**: a human user's action on a recommendation, with the user's
  identity, timestamp, optional reason, and final quantities. It records the
  `recommendation_version` the user reviewed and a client-supplied
  `idempotency_key`; a retry with the same key returns the original decision.
  Actions so far: `approve`, `reject` (`modify_and_approve` comes with order
  quantities).
- **Actor**: the authenticated principal making a request: `subject`,
  `tenant_id`, `kind` (`human` or `service`), `roles`, `auth_method`. There is
  no anonymous or default actor. Only a `human` actor with role `approver` may
  decide. Service actors cannot hold `approver`.
- **LedgerEntry**: an append-only record containing `sequence`, `prev_hash`,
  `entry_hash`, `payload` (canonical JSON), `payload_type`, `subject_id` (the
  ID of the thing recorded, such as a decision), and `recorded_at`. It references,
  by ID and content hash, everything needed to replay the decision.

## Naming rules

- Quantities in base units use the suffix `_base_qty`. Money in minor units uses
  the suffix `_minor` and has a sibling `currency` field.
- Use `business_date` for local dates and `*_at` for UTC instants.
- Never call a sales observation "demand" in code.

## Data origin (task 04)

- **Tenant.data_origin**: `live` or `demonstration`. Demonstration tenants hold
  seeded data only and are labelled in the UI.
- **ImportBatch.origin**: `upload` or `seed`. `seed` is allowed only in a
  demonstration tenant (database trigger).
