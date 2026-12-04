# Kiroween 2026 submission drafts (Memreda)

Drafts for the Devpost fields. Every claim below is implemented and covered by passing tests
in this repository, or is stated as not built. All data in the demo is synthetic.

- Live demo: https://memreda.xyz (judge password: Devpost private testing field only)
- Code: https://github.com/Laolex/memreda (Apache-2.0)

---

## Tagline (one line)

Turn unreliable retail sales exports into explainable probabilistic demand forecasts, with
every number traceable to the row it came from.

## Description

**The problem.** Independent grocery and FMCG shops in Nigeria keep sales in POS exports,
spreadsheets and notebooks. Files arrive late, with gaps from POS downtime, product codes
that change between systems, and goods bought in cartons but sold in units. Most forecasting
tools read a missing day as zero sales and hand back one number with no idea how wrong it
may be. That is the assumption Memreda is designed around. We have not yet tested it with
retailers.

**What Memreda does today.**

1. **Ingests imperfect CSV data without inventing anything.** Each uploaded file is stored
   byte for byte with its SHA-256. Every raw row is kept as read. Every rejected or flagged
   row says why, in plain language. A day with no data stays *unknown*. It becomes a true
   zero only when the file claims to cover that day. Stock counts of zero mark sales on that
   day as possibly understating demand.
2. **Forecasts demand as a range, not a number.** ORACLE, the forecasting engine, produces
   nine quantiles per product per day (1% to 99%), drawn as 50/80/90/98% bands. Models:
   seasonal naive, naive, historical mean, a negative-binomial model checked against its
   derivation, and a TSB model for intermittent sellers. A product that cannot be forecast
   (too little history, mostly out of stock, never sold) says which of those it is. It never
   gets a silent zero.
3. **Shows its evidence.** Each forecast lists the import batches it read, the knowledge time,
   input and output hashes, model, policy, seed and code version. A stored run can be
   *verified*: Memreda recomputes it at its stored knowledge time and reports `match`,
   `match_within_tolerance` (another numeric platform) or `mismatch` with the first field that
   differs. A stored value changed in the database is detected.
4. **Is honest about accuracy.** Comparisons on a tenant's own past data are labelled
   "evidence class A, optimistic", because the past is re-forecast from data as known now.
   A separate benchmark on ten synthetic demand patterns measures each model against the true
   distribution. It is labelled synthetic, and the regimes that favour one model by
   construction are named.

**How it is built.** A modular monolith: FastAPI and PostgreSQL 16 with Row-Level Security
for tenant isolation, append-only forecast tables (the application database role cannot
UPDATE or DELETE them), and a React and TypeScript front end. About 1,390 backend tests,
including Hypothesis property tests named after the invariants they check, plus a
fault-injection suite that re-introduces known bugs and requires a test to fail for each.
The demo runs on AWS Lightsail behind Caddy with automatic HTTPS. Judges sign in with a
shared password. That gives an 8-hour token limited to the synthetic tenant, with analyst
rights only.

**What it does not do (yet).** No inventory simulation, order optimization or replenishment
recommendations. Those are specified as invariants but not built. Memreda never places
orders. No accuracy claim about real retailers: no real retailer data has been evaluated.

## How we used Kiro

Memreda was built spec-first in Kiro. The `.kiro/` folder in the repository is the record.

- **Steering files** (`.kiro/steering/`, 6 files) set the rules every change had to follow:
  - product rules: advisory only, never fabricate observations, show uncertainty;
  - the domain language;
  - the module boundaries;
  - security;
  - testing;
  - `mathematical-invariants.md`, a numbered list of invariants such as I-D5 "missing is
    not zero" and I-F1 "no leakage". These IDs are never renumbered.

  Every invariant must be enforced in code and checked by a test that names its ID.
  Kiro read these files on every task, so a rule written once stayed in force.
- **Specs** (`.kiro/specs/`):
  - `retail-data-ingestion`: requirements, design and tasks for the ingestion pipeline.
  - `oracle-forecasting`: requirements, design and tasks for the forecasting engine. It
    has 26 numbered tasks; tasks 1–20 are done.

  Each task lists the tests that verify it and the `make` command that must pass before it
  counts as done.
- **Design decisions** were recorded as ADRs (`docs/adr/`, 8 so far) when a task forced a
  choice, for example how knowledge time works for backtests (ADR 0008).
- **Checkpoints with a human decision.** The model-selection rule `rule_v1` was not
  activated automatically. Kiro produced the synthetic benchmark, and a person chose to revise
  the rule. The decision is recorded in the report and the ADR.
- **Verification loop.** Kiro ran lint, `mypy --strict`, import-boundary contracts,
  integration tests against real PostgreSQL and the browser tests. A task was marked done
  only after `make verify` passed. When a commit broke the build, the failing test led to
  the fix. For example, an OpenAPI schema-name collision was caught this way.

## Built with

Python 3.12, FastAPI, Pydantic v2, PostgreSQL 16, SQLAlchemy Core, Alembic, NumPy, SciPy,
pytest, Hypothesis, React, TypeScript, Vite, Vitest, Playwright, Docker Compose, Caddy,
AWS Lightsail, Kiro.

---

## Video script (target 2:45)

| Time | Screen | Voice-over |
|---|---|---|
| 0:00–0:15 | Overview page, the "DEMO · SYNTHETIC DATA" strip | "Small shops in Nigeria run on messy sales exports. Memreda turns that data into demand forecasts you can check. Everything here is synthetic demo data." |
| 0:15–0:45 | Data → Data Quality: the bar with observed, true zero and unknown days | "Here's the first rule: a missing day is unknown, not zero. Memreda counts observed days, true zeros the file vouched for, and days with no data at all. Unknown days never turn into zeros." |
| 0:45–1:05 | Data Import: a validated file with a rejected row and its reason | "Every row is kept exactly as uploaded. A rejected row shows the original cell and the reason, in plain words." |
| 1:05–1:45 | ORACLE: pick 3 products, Compute; smooth seller chart; switch tab to the out-of-stock product | "ORACLE forecasts a range. For this steady seller, the median and the 80% interval come first, with bands out to 98%. This product was mostly out of stock, so its sales understate demand. ORACLE refuses to forecast it and says why." |
| 1:45–2:05 | Open "Evidence" under the forecast; click a batch → Evidence page with file hash | "Every forecast names the files it read, with their hashes, the knowledge time, the model and the seed. One click shows the original file." |
| 2:05–2:25 | Evaluation page: class A caveat; synthetic benchmark, switch regimes | "How good is it? On your own history it's labelled optimistic. And on synthetic data with a known answer, each model is scored against the truth, including the cases where it loses." |
| 2:25–2:45 | `.kiro/steering/mathematical-invariants.md`, then `tasks.md`, then a terminal with `make verify` passing | "We built it spec-first in Kiro. Numbered invariants, specs with tests for every task, and nothing counted as done until the full test suite passed. Memreda: forecasts you can check." |

Recording notes: 1440×900 browser, sign in before recording, compute the ORACLE forecast
once beforehand so the second run is fast. Do not show the password.
