"""Reproducibility metadata attached to every quantitative run (I-F14).

Values that cannot be determined are recorded as ``unknown`` and flagged. They are never
omitted and never invented. Reading the environment is done by the caller (app wiring), so
``collect_run_metadata`` stays a pure function of what it is given.
"""

from __future__ import annotations

import platform
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import metadata

UNKNOWN = "unknown"
_GIT_SHA = re.compile(r"[0-9a-f]{7,64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Libraries whose versions can change numerical output. Missing ones are recorded as such.
_TRACKED = ("numpy", "scipy")


@dataclass(frozen=True, slots=True)
class RunMetadata:
    code_version: str
    lock_sha256: str
    platform: Mapping[str, str]
    flags: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, object]:
        return {
            "code_version": self.code_version,
            "lock_sha256": self.lock_sha256,
            "platform": dict(sorted(self.platform.items())),
            "flags": list(self.flags),
        }


def platform_fingerprint() -> dict[str, str]:
    """Interpreter, OS, CPU architecture and tracked numerical library versions."""
    info = {
        "python": platform.python_version(),
        "implementation": sys.implementation.name,
        "machine": platform.machine() or UNKNOWN,
        "system": platform.system() or UNKNOWN,
    }
    for name in _TRACKED:
        try:
            info[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            info[name] = "not_installed"
    return info


def collect_run_metadata(
    environ: Mapping[str, str], fingerprint: Mapping[str, str] | None = None
) -> RunMetadata:
    flags: list[str] = []
    code = environ.get("MEMREDA_GIT_SHA", "").strip().lower()
    if not _GIT_SHA.fullmatch(code):
        code = UNKNOWN
        flags.append("code_version_unknown")
    lock = environ.get("MEMREDA_LOCK_SHA256", "").strip().lower()
    if not _SHA256.fullmatch(lock):
        lock = UNKNOWN
        flags.append("lock_hash_unknown")
    return RunMetadata(
        code_version=code,
        lock_sha256=lock,
        platform=dict(fingerprint if fingerprint is not None else platform_fingerprint()),
        flags=tuple(flags),
    )
