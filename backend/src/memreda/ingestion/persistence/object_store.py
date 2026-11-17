"""Filesystem ``ObjectStore`` for development and tests (S3 adapter: later, D-8).

Objects are content-addressed and written once: a temporary file is fsynced
and atomically renamed into place, then made read-only. Keys are derived from
the tenant id and content hash, never from user-supplied file names.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

_KEY = re.compile(r"[0-9a-f-]{36}/[0-9a-f]{64}")


class ObjectNotFound(Exception):
    pass


class FilesystemObjectStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.staging = self.root / ".staging"

    def _path(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError("invalid object key")
        return self.root / key

    def put_file(self, key: str, source: Path) -> None:
        target = self._path(key)
        if target.exists():
            return  # content-addressed: same key, same bytes
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as src:
                shutil.copyfileobj(src, out, 1 << 20)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, 0o444)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def open(self, key: str) -> Iterator[BinaryIO]:
        path = self._path(key)
        if not path.exists():
            raise ObjectNotFound(key)
        with path.open("rb") as handle:
            yield handle
