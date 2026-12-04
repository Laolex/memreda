# Kiroween 2026 submission drafts (Memreda)

Drafts for the Devpost fields, in Devpost's section order. Every claim is implemented and
covered by passing tests in this repository, or is stated as not built. All numbers come from
synthetic data and say so. Numbers marked *(demo)* come from the seeded demo tenant and can
shift by a day because the seeder dates data relative to the day it runs.

- Live demo: https://memreda.xyz (judge password: Devpost private testing field only)
- Code: https://github.com/Laolex/memreda (Apache-2.0)

---

## Tagline

Messy shop sales exports in, demand forecasts you can check out: ranges instead of single
numbers, unknown days kept unknown, and every value traced to the file row it came from.

## Inspiration

Independent grocery and FMCG shops in Nigeria record sales in POS exports, spreadsheets and
notebooks. The POS goes down, an upload is missed, a product code changes, rice is bought by
the 25-kg bag and sold by the cup. Most forecasting tools fill a missing day with zero, and
then report a single number with no hint of how wrong it could be. Forecasts built that way
make every gap look like a slow day.

These are working assumptions. We have not interviewed retailers yet. We wanted a forecasting
engine that refuses to guess where the data is silent, and shows how sure it is everywhere
else.

## What it does

Memreda is a web app with five workspaces: Overview, Data, ORACLE, Evaluation and Evidence.
ORACLE is the forecasting engine.

**1. Ingestion that never invents a number.**
- An uploaded CSV is stored byte for byte with its SHA-256 hash. Validation re-hashes it
  before use.
- A mapping profile describes the file's columns, date format, decimal separator and units.
  Profiles are versioned, never edited.
- Every raw row is kept as read. A rejected row shows the original cell and a plain-language
  reason. Formula-looking cells (`=`, `+`, `@`) are stored as text.
- Every day of every product gets one of three states: *observed*, *true zero* (only when
  the file claims to cover that day) or *unknown*. *(demo)* For one store over 28 days and
  20 products, the Data Quality page shows 191 observed product-days, 93 true zeros and
  276 unknown. Those 276 are never counted as zero sales.
- A zero stock count on a day flags that day's sales as possibly below real demand.
- Importing the same file twice creates nothing new.

**2. Forecasts as distributions.**
- Each forecast gives nine quantiles per product per day (1%, 5%, 10%, 25%, 50%, 75%, 90%,
  95%, 99%), shown as 50/80/90/98% bands around the median.
- Five models: naive, seasonal naive, historical mean, a negative-binomial model, and TSB for
  products that sell on few days. The negative-binomial model ships only because it passed
  its derivation checks (exact conjugacy, simulation-based calibration).
- A product that cannot be forecast gets a reason instead of a zero. The reasons are
  `cold_start`, `stale_history`, `censored_history`, `insufficient_history`,
  `no_demand_observed`, `model_ineligible`, `model_failure` and `unsupported_input`.
  *(demo)* Of the 12 forecasting demo products, 8 are forecast and 4 are refused. Each
  refusal has its reason: never sold, stale, 8 days of data, mostly out of stock.

**3. Evidence for every forecast.**
- Each forecast lists the import batches it read, the knowledge time, input and output
  hashes, model, policy, seed and code version.
- Stored runs cannot be changed: the application's database role has no UPDATE or DELETE
  rights on forecast tables, and a trigger refuses them for every role.
- `POST /forecast-runs/{id}/verify` recomputes a stored run at its original knowledge time
  and compares it with what was stored. The result is `match`, `match_within_tolerance`
  (another numeric platform, within one millionth) or `mismatch` with the first field that
  differs. In tests, a value changed directly in the database is reported as a mismatch.
  Data imported later does not change the result.

**4. Accuracy stated honestly.**
- On a tenant's own history, ORACLE re-forecasts past weeks and scores them against what was
  later recorded. The result is labelled "evidence class A, optimistic", because the past is
  re-forecast from data as known now, which is more complete than what was known then.
  Groups with fewer than 200 scored days are withheld rather than shown as a number.
- A separate benchmark uses 10 synthetic demand patterns with a known true distribution:
  40 series each, 8 weekly origins, seed 17.
  - On steady sellers the negative-binomial model has 14.7% lower loss than historical mean
    (95% interval 11.8% to 16.5%).
  - On a store closed every Sunday it fails on all 320 folds.
  - On lumpy sellers it is scored on only 16 of 320 folds.

  The page shows the losses next to the wins. It also says that several regimes come from
  the model's own family, so its advantage there is partly by construction.

**5. Safe judge access.**
- The demo signs in with a shared password, which buys an 8-hour token pinned to the
  synthetic tenant with analyst rights only.
- Failed attempts are rate-limited. Development tokens are rejected in production.

## How we built it

- **Architecture:** one FastAPI backend (Python 3.12, Pydantic v2), split into modules with
  their own PostgreSQL 16 schemas. Import boundaries are enforced by 14 `import-linter`
  contracts.
- **Database:** SQLAlchemy Core and Alembic, 8 migrations. Row-Level Security on every tenant
  table, and least-privilege database roles: migrations and the application run as different
  roles.
- **Models:** NumPy and SciPy, all models written in the repository. Quantitative code is
  pure and seeded. Time and randomness are injected, and an AST test forbids clock, global
  randomness and file access inside model code.
- **Front end:** React, TypeScript (strict) and Vite. API types are generated from the
  backend's OpenAPI document.
- **Tests:** 1,388 backend tests (pytest and Hypothesis) and 116 Vitest tests, plus
  Playwright browser tests.
  - 56 invariants (for example I-D5 "missing is not zero", I-F1 "no forecast leakage") each
    have a test that names them.
  - A fault-injection suite re-introduces known bugs into a copy of the code and requires an
    invariant test to fail for each.
- **Deployment:** Docker Compose on AWS Lightsail. Caddy is the only public service and
  provides automatic HTTPS. PostgreSQL and the API are not reachable from the internet.

## How we used Kiro

Memreda was built spec-first in Kiro. The `.kiro/` folder in the repository is the record.

- **Steering files** (`.kiro/steering/`, 6 files) hold the rules every change must follow:
  - product rules: advisory only, never fabricate observations, show uncertainty;
  - the domain vocabulary and module boundaries;
  - security and testing rules;
  - `mathematical-invariants.md`, a numbered list of invariants whose IDs never change.

  Kiro loaded these on every task, so a rule written once stayed in force for weeks of work.
- **Specs** (`.kiro/specs/`): `retail-data-ingestion` and `oracle-forecasting`, each with
  requirements, design and tasks. ORACLE has 26 numbered tasks; tasks 1–20 are done. Each
  task names the tests that verify it and the command that must pass.
- **Decision records:** when a task forced a choice, it became an ADR (8 in `docs/adr/`). For
  example, ADR 0008 covers how knowledge time limits what a backtest can claim.
- **Human checkpoints:** Kiro generated the synthetic benchmark, and a person decided from it
  to revise the model-selection rule (`rule_v1`) instead of activating it as first designed.
  The decision is written into the report and the ADR. Nothing was switched on automatically.
- **Verification loop:** Kiro ran lint, `mypy --strict`, the import contracts, integration
  tests against a real PostgreSQL, Vitest and Playwright. A task counted as done only when
  `make verify` passed. That loop also caught a commit that broke the build, an OpenAPI
  schema-name collision, and a simulation module started without a spec (reverted until it
  has one).

## Challenges we ran into

- **Missing days without moving dates.** Deleting missing days shifts every weekday and lag
  after them, so a weekly pattern lines up wrong. Each training series therefore keeps every
  calendar date with a state, and a test checks that two representations of the same calendar
  give identical forecasts (invariant I-F7).
- **What "known at the time" means.** History uploaded in one go is stamped with the upload
  time, so a backtest cannot see what was really known on each past day. We split evidence
  into three classes. Class A (statistical, available now) is labelled optimistic; class B
  needs progressive uploads; class C scores forecasts stored before the actuals existed. Only
  class C can support a claim about real-world accuracy.
- **Our best model failing.** The negative-binomial model won on steady sellers and failed on
  every fold of the closed-on-Sundays pattern. We kept that result visible and let a person
  revise the selection rule, rather than tune the benchmark until it looked good.
- **Retries and races.** A forecast run is idempotent per client request id. Two identical
  submissions racing each other store one run, and a reused id with a different body is a
  409. Tests run both cases concurrently.

## Accomplishments that we're proud of

- A stored forecast can be re-checked later, and a change to any stored value is detected.
- Unknown is never displayed or counted as zero, from the database to the chart.
- The benchmark shows the cases where our best model loses.

## What we learned

- Writing invariants before code changed the code. Once "missing is not zero" was a numbered,
  tested rule, it applied everywhere at once: the database read, the quality counts, the
  model inputs, the metrics and the chart all had to treat a gap as unknown.
- A spec with explicit "cannot be claimed" rows (production accuracy, promotions, cold start,
  business impact) kept the product and this write-up honest.
- Independent verification matters even with an AI pair: the full test suite, not the commit
  message, decided what was done.

## What's next for Memreda

In order. Each step gets a Kiro spec (requirements, design, tasks) before code, and builds
on invariants that are already written.

1. **Talk to retailers.** Put the import flow in front of shop owners in Lagos with their own
   exports. Check the assumptions above, especially how often days are missing and how
   products are bought and sold.
2. **Finish ORACLE's evidence (tasks 20a–26).**
   - Activate the revised model-selection rule.
   - Store backtests.
   - Add live scoring of stored forecasts once real sales come in (class C, the only evidence
     that supports a claim about production accuracy).
   - Add calibration reports and an evidence gate for each model.
3. **Inventory simulation.** Sample demand paths from stored forecasts, plus lead times from
   supplier terms. Report stockout probability, fill rate, ending stock and holding cost, each
   with a Monte Carlo error. Invariants I-S1 to I-S4 are already written: stock balance,
   bounds, seeded reproducibility, error reporting.
4. **Order optimization.** Choose order quantities in whole packs under a budget, minimum
   order quantities and shelf capacity, using Google OR-Tools with deterministic solver
   settings. Each constraint is a named object that a test checks independently of the
   solver. An infeasible problem is reported as infeasible, never relaxed quietly
   (invariants I-O1 to I-O5).
5. **Explainable recommendations with human approval.** Each recommended order shows its
   forecast range, simulated outcomes and the constraints that limited it.
   - Only an authenticated person with the approver role can approve.
   - Every decision goes into an append-only, hash-chained ledger, which is already built and
     tested.
   - Memreda stays advisory: it never places an order.
6. **Production readiness.** A real identity provider (Amazon Cognito is the candidate), a
   managed database, backups, and a data-protection review under the Nigeria Data Protection
   Act before any personal data is stored.

## Built with

python, fastapi, pydantic, postgresql, sqlalchemy, alembic, numpy, scipy, pytest, hypothesis,
react, typescript, vite, vitest, playwright, docker, caddy, aws-lightsail, kiro

---

## Video script (target 2:45)

| Time | Screen | Voice-over |
|---|---|---|
| 0:00–0:15 | Overview page, the "DEMO · SYNTHETIC DATA" strip | "Small shops in Nigeria run on messy sales exports. Memreda turns them into demand forecasts you can check. Everything you'll see is synthetic demo data." |
| 0:15–0:45 | Data → Data Quality: the bar with observed, true zero and unknown | "The first rule: a missing day is unknown, not zero. Here, 276 product-days have no data. Memreda keeps them unknown, and only counts a zero when the file says it covers that day." |
| 0:45–1:05 | Data Import: a validated file with a rejected row and its reason | "Every row is kept exactly as uploaded. A rejected row shows the original cell and the reason, in plain words." |
| 1:05–1:45 | ORACLE: pick DEMO-FC-SMOOTH, GAPPY and CENSORED, Compute; read the headline; switch to CENSORED | "ORACLE forecasts a range. For this steady seller, the median and the 80% interval come first, with bands out to 98%. This one was mostly out of stock, so its sales understate demand. ORACLE refuses to forecast it and says why." |
| 1:45–2:05 | Open "Evidence" under the forecast; click a batch → its source file hash | "Every forecast names the files it read, with their hashes, the knowledge time, the model and the seed. Stored forecasts can be re-verified later, and a change to any stored value is caught." |
| 2:05–2:25 | Evaluation: the class A caveat; benchmark "smooth", then "closed sundays" | "How good is it? On your own history it's labelled optimistic. On synthetic data with a known answer, our best model wins on steady sellers and fails on a store closed on Sundays. We show both." |
| 2:25–2:45 | `.kiro/steering/mathematical-invariants.md`, `tasks.md`, then `make verify` passing | "We built it spec-first in Kiro: numbered invariants, a spec and tests for every task, nothing done until the full suite passed. Next: retailer pilots, then simulation and order optimization. All advisory, with human approval." |

Recording notes: 1440×900 browser window. Sign in before recording, and compute the ORACLE
forecast once beforehand so the recorded run is fast. Never show the password.
