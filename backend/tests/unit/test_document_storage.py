from pathlib import Path

import pytest

from app.storage.interface import DocumentStorageError
from app.storage.local_filesystem import LocalFilesystemDocumentStorage


def test_storage_uses_distinct_opaque_keys_and_keeps_bytes(tmp_path: Path) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)

    first = storage.store([b"first"])
    second = storage.store([b"second"])

    assert first != second
    assert "resume" not in first
    assert (tmp_path / first[:2] / f"{first[2:]}.blob").read_bytes() == b"first"
    assert (tmp_path / second[:2] / f"{second[2:]}.blob").read_bytes() == b"second"


@pytest.mark.parametrize("key", ["../escape", "", "!" * 43, "x/y" + "a" * 40])
def test_storage_rejects_invalid_keys(tmp_path: Path, key: str) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)

    with pytest.raises(ValueError, match="Invalid storage key"):
        storage.delete(key)


def test_storage_cleans_partial_file_after_stream_failure(tmp_path: Path) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)

    def broken_chunks():
        yield b"partial contents"
        raise RuntimeError("source read failed")

    with pytest.raises(RuntimeError, match="source read failed"):
        storage.store(broken_chunks())

    assert list(tmp_path.rglob("*.blob")) == []


def test_storage_does_not_overwrite_existing_object(tmp_path: Path, monkeypatch) -> None:
    import app.storage.local_filesystem as local_storage

    storage = LocalFilesystemDocumentStorage(tmp_path)
    key = "A" * 43
    monkeypatch.setattr(local_storage.secrets, "token_urlsafe", lambda _: key)
    destination = tmp_path / key[:2] / f"{key[2:]}.blob"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"original")

    with pytest.raises(DocumentStorageError, match="unique storage key"):
        storage.store([b"replacement"])

    assert destination.read_bytes() == b"original"
