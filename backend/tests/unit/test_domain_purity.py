"""Forecasting and evaluation domain code is pure (design 8.2, testing.md).

Import-linter forbids framework and adapter imports. It cannot see a call to the clock, global
randomness, the environment or the file system, so this test reads the syntax tree of every
domain module. Time and randomness must be injected (``Clock``, ``RandomSource``).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "memreda"
PURE_PACKAGES = ("forecasting/domain", "evaluation/domain")

FORBIDDEN_MODULES = {
    "random": "global randomness: use the injected RandomSource",
    "secrets": "randomness: use the injected RandomSource",
    "time": "reads the clock: use the injected Clock",
    "os": "environment and file system access",
    "pathlib": "file system access",
    "io": "file and stream access",
    "socket": "network access",
    "subprocess": "process access",
    "numpy.random": "global randomness: use the injected RandomSource",
}
FORBIDDEN_NAMES = {
    "uuid1": "a time- and host-dependent identifier",
    "uuid4": "an unseeded random identifier",
    "now": "reads the clock",
    "utcnow": "reads the clock",
    "today": "reads the clock",
    "environ": "environment access",
    "getenv": "environment access",
}
FORBIDDEN_CALLS = {"open": "file access", "input": "console input", "print": "console output"}


def violations(source: str, filename: str = "<snippet>") -> list[str]:
    found: list[str] = []
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for module, why in FORBIDDEN_MODULES.items():
                    if alias.name == module or alias.name.startswith(module + "."):
                        found.append(f"{filename}:{node.lineno} import {alias.name}: {why}")
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            for module, why in FORBIDDEN_MODULES.items():
                if node.module == module or node.module.startswith(module + "."):
                    found.append(f"{filename}:{node.lineno} from {node.module}: {why}")
            for alias in node.names:
                if alias.name in FORBIDDEN_NAMES:
                    why = FORBIDDEN_NAMES[alias.name]
                    found.append(f"{filename}:{node.lineno} import {alias.name}: {why}")
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
            found.append(f"{filename}:{node.lineno} .{node.attr}: {FORBIDDEN_NAMES[node.attr]}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FORBIDDEN_CALLS
        ):
            found.append(
                f"{filename}:{node.lineno} {node.func.id}(): {FORBIDDEN_CALLS[node.func.id]}"
            )
    return found


def domain_files() -> list[Path]:
    files = [p for package in PURE_PACKAGES for p in sorted((SRC / package).rglob("*.py"))]
    assert files, "no domain modules found: the paths in this test are out of date"
    return files


def test_domain_modules_read_no_clock_randomness_environment_or_files() -> None:
    found = [
        v
        for path in domain_files()
        for v in violations(path.read_text(), str(path.relative_to(SRC)))
    ]
    assert found == []


def test_both_pure_packages_are_covered() -> None:
    names = {p.relative_to(SRC).parts[0] for p in domain_files()}
    assert names == {"forecasting", "evaluation"}


@pytest.mark.parametrize(
    "snippet",
    [
        "import random\nrandom.random()\n",
        "from random import choice\n",
        "import numpy.random as npr\n",
        "from numpy.random import default_rng\n",
        "import time\n",
        "from datetime import datetime\nx = datetime.now()\n",
        "from datetime import date\nx = date.today()\n",
        "from datetime import datetime\nx = datetime.utcnow()\n",
        "from uuid import uuid4\n",
        "import uuid\nx = uuid.uuid4()\n",
        "import os\n",
        "from os import environ\n",
        "x = open('f.csv').read()\n",
        "from pathlib import Path\n",
        "print('debug')\n",
    ],
)
def test_the_checker_catches_each_kind_of_impurity(snippet: str) -> None:
    assert violations(snippet) != []


@pytest.mark.parametrize(
    "snippet",
    [
        "from uuid import UUID\n",
        "from datetime import date, timedelta\nx = date(2026, 1, 1) + timedelta(days=1)\n",
        "from memreda.core.random import CounterRandom\n",
        "import math\nx = math.log(2)\n",
        "from fractions import Fraction\n",
    ],
)
def test_the_checker_allows_pure_code(snippet: str) -> None:
    assert violations(snippet) == []
