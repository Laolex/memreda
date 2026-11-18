"""Filesystem ``ObjectStore`` for development and tests (S3 adapter: later, D-8).

Objects are content-addressed (``<tenant_id>/<sha256>``) and written once:

1. the bytes are copied to a private temporary file in the destination directory
   and fsynced;
2. the file is made owner-read-only (0400);
3. it is published with ``os.link``, which fails if the name already exists, so a
   stored object is never replaced, and the temporary name is removed;
4. the directory is fsynced so the new name survives a crash.

Permissions: every directory the store manages (root, ``.staging``, one per
tenant) is mode 0700 and owned by the running user, and objects are 0400. They
are tightened on first use even if a directory already exists with wider bits.

Read-only mode bits protect against accidents, not against a user or process
with write access to the volume. They are **not** an immutability guarantee.
Integrity is enforced by the hash: ingestion re-hashes the stored bytes before it
uses them (invariant I-D1).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

DIR_MODE = 0o700
FILE_MODE = 0o400
_KEY = re.compile(r"[0-9a-f-]{36}/[0-9a-f]{64}")


class ObjectNotFoundError(OSError):
    pass


class ObjectStoreError(OSError):
    """The store's on-disk state is not what the code requires (ownership, type, size)."""


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_private_dir(path: Path) -> None:
    """Create ``path`` (0700) or tighten it to 0700. Refuses symlinks and foreign owners."""
    created = False
    try:
        os.mkdir(path, DIR_MODE)
        created = True
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ObjectStoreError(f"{path.name} is not a directory (symlinks are refused)")
    if info.st_uid != os.getuid():
        raise ObjectStoreError(f"{path.name} is not owned by the running user")
    if stat.S_IMODE(info.st_mode) != DIR_MODE:
        os.chmod(path, DIR_MODE)  # mkdir's mode is reduced by the umask; set it explicitly
    if created:
        _fsync_dir(path.parent)


class FilesystemObjectStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.staging = self.root / ".staging"

    def _path(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError("invalid object key")
        return self.root / key

    def _ensure_root(self) -> None:
        self.root.parent.mkdir(parents=True, exist_ok=True)
        _ensure_private_dir(self.root)

    def ensure_staging_dir(self) -> Path:
        """The private directory where uploads are streamed before they are stored."""
        self._ensure_root()
        _ensure_private_dir(self.staging)
        return self.staging

    def put_file(self, key: str, source: Path) -> None:
        target = self._path(key)
        self._ensure_root()
        _ensure_private_dir(target.parent)
        if target.exists():
            # Content-addressed: same key means same bytes. A size mismatch means the
            # stored file was damaged or replaced; refuse to pretend it is fine.
            if target.stat().st_size != source.stat().st_size:
                raise ObjectStoreError(f"stored object {key[-12:]} has an unexpected size")
            return
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")  # created 0600
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as src:
                shutil.copyfileobj(src, out, 1 << 20)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, FILE_MODE)
            # Atomic and never replaces an existing object. FileExistsError means a
            # concurrent writer stored identical content first, which is fine.
            with contextlib.suppress(FileExistsError):
                os.link(tmp, target)
            _fsync_dir(target.parent)
        finally:
            Path(tmp).unlink(missing_ok=True)

    @contextmanager
    def open(self, key: str) -> Iterator[BinaryIO]:
        path = self._path(key)
        if not path.exists():
            raise ObjectNotFoundError(key)
        with path.open("rb") as handle:
            yield handle
