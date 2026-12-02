# Canonical development commands. Run from the repository root.
#
# Pytest pass-through:
#   K="expr"     passed to pytest -k     e.g. make test-unit K="config or health"
#   ARGS="..."   any other pytest args   e.g. make test ARGS="-x -vv"
# Hypothesis profile: HYPOTHESIS_PROFILE=ci (default, derandomized) or dev (broader).

SHELL := /bin/bash
.DEFAULT_GOAL := help

BACKEND  := backend
ENV_FILE := $(CURDIR)/.env
# Load .env into backend commands when it exists (unit tests do not need it).
UV_ENV   := $(if $(wildcard $(ENV_FILE)),--env-file $(ENV_FILE),)
UV_RUN   := cd $(BACKEND) && uv run --locked $(UV_ENV)
PYTEST   := $(UV_RUN) pytest $(if $(K),-k "$(K)",) $(ARGS)
COMPOSE  := docker compose

.PHONY: help install env db-up db-down db-migrate test test-unit test-property report-negbin report-tsb report-benchmark \
        test-integration measure-ingestion frontend-install frontend-check frontend-test frontend-e2e frontend-build seed-demo dev-api dev-ui lint format typecheck verify run

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-17s %s\n", $$1, $$2}'

install: ## Create backend/.venv from uv.lock (runtime + dev groups)
	cd $(BACKEND) && uv sync --locked

env: ## Create .env with random local passwords (never overwrites)
	./scripts/init-env.sh

db-up: _require-env ## Start local PostgreSQL 16 and wait until healthy
	$(COMPOSE) up -d --wait postgres

db-down: ## Stop local PostgreSQL (data volume is kept)
	$(COMPOSE) down

db-migrate: _require-env ## Apply migrations to the dev database (as migrator role)
	$(UV_RUN) alembic upgrade head

test: ## Run all tests (integration tests need make db-up)
	$(PYTEST)

test-unit: ## Unit tests (no database)
	$(PYTEST) tests/unit

test-property: ## Hypothesis property tests
	$(PYTEST) tests/property

test-integration: _require-env ## Integration tests against PostgreSQL (needs make db-up)
	$(PYTEST) tests/integration

measure-ingestion: _require-env ## Time synchronous ingestion at several sizes (prints MEASURE lines)
	cd $(BACKEND) && MEMREDA_MEASURE_INGESTION=1 uv run --locked $(UV_ENV) pytest tests/integration/test_ingestion_measure.py -s -q -p no:cacheprovider

lint: ## Ruff lint + format check + import boundary contracts
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .
	$(UV_RUN) lint-imports --no-logo

format: ## Apply ruff formatting and safe fixes
	$(UV_RUN) ruff format .
	$(UV_RUN) ruff check --fix .

typecheck: ## mypy --strict on src and tests
	$(UV_RUN) mypy

verify: lint typecheck test frontend-check frontend-test ## Everything CI runs (e2e is separate: make frontend-e2e)
frontend-install: ## Install frontend dependencies from pnpm-lock.yaml
	cd frontend && pnpm install --frozen-lockfile
frontend-check: ## tsc --noEmit (strict) and ESLint
	cd frontend && pnpm exec tsc --noEmit && pnpm exec eslint .
frontend-test: ## Vitest (stubbed fetch, no backend needed)
	cd frontend && pnpm exec vitest run
frontend-build: ## Production build of the static frontend
	cd frontend && pnpm exec vite build
frontend-e2e: _require-env ## Playwright against the real backend and memreda_test (needs db-up; do not run with pytest)
	cd frontend && pnpm exec playwright test
report-negbin: ## Regenerate the synthetic negbin verification report (about 15 min)
	cd backend && PYTHONPATH=. uv run --locked python -m tests.fixtures.synthetic.negbin_report

report-tsb: ## Regenerate the synthetic tsb_empirical sensitivity report (seconds)
	cd backend && PYTHONPATH=. uv run --locked python -m tests.fixtures.synthetic.tsb_report

report-benchmark: ## Regenerate the synthetic 5-model benchmark report (about 25 min; ARGS="--export DIR")
	cd backend && PYTHONPATH=. uv run --locked python -m tests.fixtures.synthetic.benchmark_report $(ARGS)

seed-demo: _require-env ## Create the labelled demonstration tenant (idempotent)
	$(UV_RUN) python -m memreda.admin seed-demo
dev-api: _require-env ## Run the API with development authentication enabled
	MEMREDA_DEV_AUTH_ENABLED=true $(UV_RUN) uvicorn memreda.app:create_app --factory --host 127.0.0.1 --port 8000
dev-ui: ## Run the Vite dev server (proxies /api to the backend)
	cd frontend && pnpm exec vite

run: _require-env ## Run the API locally with reload
	$(UV_RUN) uvicorn memreda.app:create_app --factory --reload --host 127.0.0.1 --port 8000

.PHONY: _require-env
_require-env:
	@test -f $(ENV_FILE) || { echo "Missing .env. Run 'make env' first." >&2; exit 1; }
