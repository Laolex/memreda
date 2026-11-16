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
    assert packages == {*MODULES, "core"}, "new module: add it to .importlinter"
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
    _write(src_copy, "memreda/ingestion/api.py", "")
    _write(src_copy, "memreda/forecasting/reader.py", "import memreda.ingestion.api\n")
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr


def test_module_may_import_its_own_internals(src_copy: Path) -> None:
    _write(src_copy, "memreda/ingestion/domain/__init__.py", "")
    _write(src_copy, "memreda/ingestion/domain/fields.py", "")
    _write(src_copy, "memreda/ingestion/api.py", "import memreda.ingestion.domain.fields\n")
    result = _lint_imports(src_copy)
    assert result.returncode == 0, result.stdout + result.stderr
