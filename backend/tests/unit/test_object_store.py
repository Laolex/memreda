"""Filesystem object store: permissions, atomic publish, no clobbering (task 03A).

Mode bits are checked under ``umask(0)`` so the result cannot come from a restrictive
process umask. They are an accident guard, not an immutability guarantee: the store's
integrity rests on hashes (see tests/integration/test_ingestion_hardening.py).
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from memreda.ingestion.persistence.object_store import (
    DIR_MODE,
    FILE_MODE,
    FilesystemObjectStore,
    ObjectNotFoundError,
    ObjectStoreError,
)

DIGEST = "a" * 64


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def permissive_umask() -> Iterator[None]:
    old = os.umask(0)
    yield
    os.umask(old)


@pytest.fixture
def store(tmp_path: Path) -> FilesystemObjectStore:
    return FilesystemObjectStore(tmp_path / "var" / "objects")


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.csv"
    path.write_bytes(b"a,b\n1,2\n")
    return path


def key_for(tenant: str | None = None, digest: str = DIGEST) -> str:
    return f"{tenant or uuid4()}/{digest}"


def test_directories_are_private_and_objects_are_owner_read_only(
    store: FilesystemObjectStore, source: Path
) -> None:
    key = key_for()
    store.put_file(key, source)
    staging = store.ensure_staging_dir()
    assert mode(store.root) == DIR_MODE == 0o700
    assert mode(staging) == 0o700
    assert mode(store.root / key.split("/")[0]) == 0o700
    assert mode(store.root / key) == FILE_MODE == 0o400
    # Nothing is readable or writable by group or others, anywhere in the store.
    for path in [store.root, staging, *store.root.rglob("*")]:
        assert mode(path) & 0o077 == 0, path


def test_missing_parent_directories_are_created(tmp_path: Path, source: Path) -> None:
    deep = FilesystemObjectStore(tmp_path / "a" / "b" / "objects")
    deep.put_file(key_for(), source)
    assert mode(deep.root) == 0o700


def test_existing_wide_directories_are_tightened(tmp_path: Path, source: Path) -> None:
    root = tmp_path / "objects"
    tenant = str(uuid4())
    (root / tenant).mkdir(parents=True)
    (root / ".staging").mkdir()
    for path in (root, root / tenant, root / ".staging"):
        os.chmod(path, 0o777)  # noqa: S103 - deliberately wide, to prove it is tightened
    store = FilesystemObjectStore(root)
    store.put_file(key_for(tenant), source)
    store.ensure_staging_dir()
    assert [mode(p) for p in (root, root / tenant, root / ".staging")] == [0o700] * 3


def test_staging_files_are_private(store: FilesystemObjectStore) -> None:
    staging = store.ensure_staging_dir()
    with tempfile.NamedTemporaryFile(dir=staging) as handle:
        assert mode(Path(handle.name)) == 0o600
    assert list(staging.iterdir()) == []


def test_a_stored_object_is_never_replaced(store: FilesystemObjectStore, source: Path) -> None:
    key = key_for()
    store.put_file(key, source)
    target = store.root / key
    before = target.stat()
    store.put_file(key, source)  # same key again: left untouched
    after = target.stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
    assert target.read_bytes() == source.read_bytes()


def test_a_damaged_existing_object_is_reported_not_trusted(
    store: FilesystemObjectStore, source: Path
) -> None:
    key = key_for()
    store.put_file(key, source)
    target = store.root / key
    os.chmod(target, 0o600)
    target.write_bytes(b"short")
    with pytest.raises(ObjectStoreError, match="unexpected size"):
        store.put_file(key, source)


def test_publish_is_atomic_and_leaves_no_temporary_files(
    store: FilesystemObjectStore, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = key_for()
    store.put_file(key, source)
    names = {p.name for p in (store.root / key.split("/")[0]).iterdir()}
    assert names == {DIGEST}

    other = key_for(digest="b" * 64)

    def explode(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copyfileobj", explode)
    with pytest.raises(OSError, match="disk full"):
        store.put_file(other, source)
    assert not (store.root / other).exists()  # nothing half-written is visible
    assert not any(p.name.startswith(".tmp-") for p in store.root.rglob("*"))


def test_file_and_parent_directory_are_fsynced_in_order(
    store: FilesystemObjectStore, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_fsync = os.fsync
    events: list[str] = []

    def spy(fd: int) -> None:
        events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    key = key_for()
    store.put_file(key, source)
    # Creating the root and tenant directories syncs their parents; then the file
    # content is synced before the name is published, and the directory afterwards.
    assert events[-2:] == ["file", "dir"]
    assert events.count("file") == 1
    assert events.count("dir") >= 3  # root's parent, root, tenant dir (+ publish)


def test_symlinked_tenant_directories_are_refused(
    store: FilesystemObjectStore, source: Path, tmp_path: Path
) -> None:
    store.ensure_staging_dir()
    tenant = str(uuid4())
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (store.root / tenant).symlink_to(outside)
    with pytest.raises(ObjectStoreError, match="not a directory"):
        store.put_file(key_for(tenant), source)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "key", ["../../etc/passwd", f"{uuid4()}/../x", f"{uuid4()}/{'A' * 64}", "x/y", ""]
)
def test_only_content_addressed_keys_are_accepted(
    store: FilesystemObjectStore, source: Path, key: str
) -> None:
    with pytest.raises(ValueError, match="invalid object key"):
        store.put_file(key, source)
    with pytest.raises(ValueError, match="invalid object key"), store.open(key):
        pass


def test_open_reads_back_the_exact_bytes(store: FilesystemObjectStore, source: Path) -> None:
    key = key_for()
    store.put_file(key, source)
    with store.open(key) as handle:
        assert handle.read() == source.read_bytes()
    with pytest.raises(ObjectNotFoundError), store.open(key_for(digest="c" * 64)):
        pass


def test_mode_bits_alone_do_not_prevent_modification_by_the_owner(
    store: FilesystemObjectStore, source: Path
) -> None:
    """Documents the limit of the permission guard: the owner can still change the file."""
    key = key_for()
    store.put_file(key, source)
    target = store.root / key
    os.chmod(target, 0o600)
    target.write_bytes(b"tampered")
    assert target.read_bytes() == b"tampered"
