"""Module boundary contracts (architecture.md, "Dependency rules").

Runs ``lint-imports`` on the real source tree, then on throwaway copies with
deliberate violations, to prove the contracts actually detect them.
"""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src"
CONFIG = BACKEND / ".importlinter"
MODULES = (
    "catalog",
    "ingestion",
    "forecasting",
    "evaluation",
    "simulation",
    "optimization",
    "recommendation",
    "ledger",
)


def _lint_imports(src_root: Path) -> subprocess.CompletedProcess[str]:
    lint_imports = shutil.which("lint-imports")
    assert lint_imports is not None, "lint-imports not installed (run make install)"
    env = os.environ | {"PYTHONPATH": str(src_root)}
    return subprocess.run(
        [lint_imports, "--config", str(CONFIG), "--no-cache", "--no-logo"],
        cwd=src_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def src_copy(tmp_path: Path) -> Path:
    shutil.copytree(SRC / "memreda", tmp_path / "memreda")
    return tmp_path


def _write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_contracts_pass_on_current_tree() -> None:
    result = _lint_imports(SRC)
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_module_package_is_covered_by_contracts() -> None:
    parser = configparser.ConfigParser()
    parser.read(CONFIG)
    layers = parser["importlinter:contract:module-layers"]["layers"]
    packages = {p.name for p in (SRC / "memreda").iterdir() if (p / "__init__.py").exists()}
    assert packages == {*MODULES, "core", "application", "web"}, "add it to .importlinter"
    for package in ("application", "web"):
        assert f"memreda.{package}" in layers
    for module in MODULES:
        assert f"memreda.{module}" in layers
        assert parser.has_section(f"importlinter:contract:{module}-public-api")


def test_upstream_module_importing_downstream_is_rejected(src_copy: Path) -> None:
    _write(src_copy, "memreda/ingestion/leak.py", "import memreda.forecasting\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0
    assert "memreda.ingestion.leak -> memreda.forecasting" in result.stdout


def test_core_importing_a_module_is_rejected(src_copy: Path) -> None:
    _write(src_copy, "memreda/core/leak.py", "import memreda.catalog\n")
    assert _lint_imports(src_copy).returncode != 0


def test_sibling_modules_are_independent(src_copy: Path) -> None:
    _write(src_copy, "memreda/simulation/leak.py", "import memreda.evaluation\n")
    assert _lint_imports(src_copy).returncode != 0


def test_importing_another_modules_internals_is_rejected(src_copy: Path) -> None:
    _write(src_copy, "memreda/ingestion/persistence/__init__.py", "")
    _write(src_copy, "memreda/ingestion/persistence/tables.py", "")
    _write(
        src_copy, "memreda/forecasting/reader.py", "import memreda.ingestion.persistence.tables\n"
    )
    result = _lint_imports(src_copy)
    assert result.returncode != 0
    assert "memreda.forecasting.reader -> memreda.ingestion.persistence.tables" in result.stdout


def test_importing_another_modules_public_api_is_allowed(src_copy: Path) -> None:
    # Not forecasting: ADR 0006 forbids it from importing ingestion at all.
    _write(src_copy, "memreda/ingestion/api.py", "")
    _write(src_copy, "memreda/simulation/reader.py", "import memreda.ingestion.api\n")
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr


def test_module_may_import_its_own_internals(src_copy: Path) -> None:
    _write(src_copy, "memreda/ingestion/domain/__init__.py", "")
    _write(src_copy, "memreda/ingestion/domain/fields.py", "")
    _write(src_copy, "memreda/ingestion/api.py", "import memreda.ingestion.domain.fields\n")
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------- task 02 rules


@pytest.mark.parametrize(
    ("importer", "imported"),
    [
        ("memreda/recommendation/leak.py", "memreda.ledger"),
        ("memreda/ledger/leak.py", "memreda.recommendation"),
        ("memreda/ledger/leak.py", "memreda.recommendation.api"),
        ("memreda/recommendation/leak.py", "memreda.application"),
    ],
)
def test_recommendation_and_ledger_are_independent(
    src_copy: Path, importer: str, imported: str
) -> None:
    _write(src_copy, importer, f"import {imported}\n")
    assert _lint_imports(src_copy).returncode != 0


DOMAIN_FORBIDDEN = [
    "fastapi",
    "starlette.requests",
    "sqlalchemy",
    "psycopg",
    "alembic",
    "uvicorn",
    "httpx2",
    "pydantic_settings",
    "memreda.core.db",
    "memreda.core.unit_of_work",
    "memreda.core.auth",
    "memreda.web",
    "memreda.app",
    "memreda.application",
    "memreda.ledger.persistence.repository",
]


@pytest.mark.parametrize("imported", DOMAIN_FORBIDDEN)
def test_domain_purity_rejects_framework_and_adapter_imports(src_copy: Path, imported: str) -> None:
    _write(src_copy, "memreda/ledger/domain/leak.py", f"import {imported}\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0, f"domain import of {imported} was not caught"
    assert "Domain code imports no frameworks" in result.stdout


def test_domain_purity_catches_indirect_imports(src_copy: Path) -> None:
    """core.problems imports fastapi, so importing it from domain is a violation too."""
    _write(src_copy, "memreda/recommendation/domain/leak.py", "import memreda.core.problems\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0
    assert "memreda.core.problems -> fastapi" in result.stdout


def test_domain_purity_applies_to_new_modules_domain_packages(src_copy: Path) -> None:
    _write(src_copy, "memreda/ingestion/domain/__init__.py", "")
    _write(src_copy, "memreda/ingestion/domain/fields.py", "import sqlalchemy\n")
    assert _lint_imports(src_copy).returncode != 0


def test_domain_may_import_pure_kernel(src_copy: Path) -> None:
    _write(
        src_copy,
        "memreda/ledger/domain/ok.py",
        "import pydantic\nimport memreda.core.clock\nimport memreda.core.errors\n"
        "import memreda.core.identity\nimport memreda.core.decimal\n",
    )
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "imported", ["sqlalchemy", "fastapi", "memreda.core.unit_of_work", "memreda.web"]
)
def test_application_purity_rejects_infrastructure(src_copy: Path, imported: str) -> None:
    _write(src_copy, "memreda/application/leak.py", f"import {imported}\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0
    assert "Application layer imports no" in result.stdout


def test_application_may_not_reach_module_internals(src_copy: Path) -> None:
    _write(
        src_copy, "memreda/application/leak.py", "import memreda.ledger.persistence.repository\n"
    )
    assert _lint_imports(src_copy).returncode != 0


# ---------------------------------------------------------------- ADR 0006 (task 05 spec)
@pytest.mark.parametrize(
    "imported",
    ["memreda.ingestion", "memreda.ingestion.api", "memreda.catalog", "memreda.catalog.api"],
)
def test_forecasting_may_not_import_ingestion_or_catalog_even_through_their_apis(
    src_copy: Path, imported: str
) -> None:
    _write(src_copy, "memreda/forecasting/domain/leak.py", f"import {imported}\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0, f"forecasting import of {imported} was not caught"
    assert "Forecasting never imports ingestion or catalog" in result.stdout


def test_forecasting_may_import_the_pure_kernel(src_copy: Path) -> None:
    _write(
        src_copy,
        "memreda/forecasting/domain/ok.py",
        "import memreda.core.decimal\nimport memreda.core.random\nimport memreda.core.canonical\n",
    )
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "imported",
    ["memreda.ingestion", "memreda.ingestion.api", "memreda.catalog", "memreda.catalog.api"],
)
def test_evaluation_may_not_import_ingestion_or_catalog(src_copy: Path, imported: str) -> None:
    _write(src_copy, "memreda/evaluation/domain/leak.py", f"import {imported}\n")
    result = _lint_imports(src_copy)
    assert result.returncode != 0, f"evaluation import of {imported} was not caught"
    assert "Evaluation never imports ingestion or catalog" in result.stdout


def test_evaluation_may_use_forecasting_through_its_public_api_only(src_copy: Path) -> None:
    _write(src_copy, "memreda/forecasting/api.py", "")
    _write(src_copy, "memreda/evaluation/domain/ok.py", "import memreda.forecasting.api\n")
    ok = _lint_imports(src_copy)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    _write(src_copy, "memreda/forecasting/domain/__init__.py", "")
    _write(src_copy, "memreda/forecasting/domain/series.py", "")
    _write(
        src_copy, "memreda/evaluation/domain/bad.py", "import memreda.forecasting.domain.series\n"
    )
    bad = _lint_imports(src_copy)
    assert bad.returncode != 0
    assert "memreda.evaluation.domain.bad -> memreda.forecasting.domain.series" in bad.stdout


def test_forecasting_may_not_import_evaluation(src_copy: Path) -> None:
    _write(src_copy, "memreda/forecasting/leak.py", "import memreda.evaluation\n")
    assert _lint_imports(src_copy).returncode != 0
