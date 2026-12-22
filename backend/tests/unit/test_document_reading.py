from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.candidate_document import CandidateDocument
from app.models.candidate_profile import CandidateProfile
from app.models.user_account import UserAccount
from app.services.document_reading import (
    DocumentIntegrityMismatchError,
    DocumentNotFoundError,
    DocumentReadingService,
    InvalidStorageKeyError,
    StorageReadFailureError,
    StoredContentTooLargeError,
    StoredObjectMissingError,
)
from app.storage.interface import DocumentStorageError
from app.storage.local_filesystem import LocalFilesystemDocumentStorage


@pytest.fixture
def database() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _document(
    session: Session,
    storage: LocalFilesystemDocumentStorage,
    *,
    owner: str = "one",
    content: bytes = b"verified document bytes",
    storage_key: str | None = None,
) -> tuple[CandidateDocument, bytes]:
    now = datetime.now(UTC)
    user_id, candidate_id = uuid4(), uuid4()
    session.add(
        UserAccount(
            user_id=user_id,
            email=f"{owner}@example.test",
            password_hash="hash",
            account_status="active",
            created_at=now,
            updated_at=now,
        )
    )
    session.add(
        CandidateProfile(
            candidate_id=candidate_id,
            user_id=user_id,
            profile_version=1,
            created_at=now,
            updated_at=now,
        )
    )
    if storage_key is None:
        storage_key = storage.store([content])
    document = CandidateDocument(
        document_id=uuid4(),
        candidate_id=candidate_id,
        document_type="master_resume",
        storage_key=storage_key,
        file_hash=hashlib.sha256(content).hexdigest(),
        mime_type="application/pdf",
        document_status="uploaded",
        is_current_master=True,
        is_immutable=True,
        created_at=now,
    )
    session.add(document)
    session.commit()
    return document, content


def test_reads_candidate_owned_document_and_returns_exact_verified_bytes(
    database: Session, tmp_path: Path
) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, original = _document(database, storage)
    original_hash, original_key = document.file_hash, document.storage_key

    with DocumentReadingService(storage).read_verified(
        database, candidate_id=document.candidate_id, document_id=document.document_id
    ) as verified:
        verified_stream = verified.stream
        assert verified.stream.read() == original
        assert verified.file_hash == hashlib.sha256(original).hexdigest()
        assert verified.size == len(original)
        assert verified.mime_type == "application/pdf"
    assert verified_stream.closed

    database.refresh(document)
    assert document.file_hash == original_hash
    assert document.storage_key == original_key
    assert (tmp_path / original_key[:2] / f"{original_key[2:]}.blob").read_bytes() == original


def test_candidate_scoped_lookup_hides_another_candidates_document(
    database: Session, tmp_path: Path
) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage)
    other_user_id = uuid4()
    other_profile = CandidateProfile(
        candidate_id=uuid4(),
        user_id=other_user_id,
        profile_version=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    database.add(
        UserAccount(
            user_id=other_user_id,
            email="other@example.test",
            password_hash="hash",
            account_status="active",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
    )
    database.add(other_profile)
    database.commit()
    wrong_candidate_id = other_profile.candidate_id
    with pytest.raises(DocumentNotFoundError):
        DocumentReadingService(storage).read_verified(
            database,
            candidate_id=wrong_candidate_id,
            document_id=document.document_id,
        )


def test_rejects_corrupted_stored_bytes_without_returning_content(
    database: Session, tmp_path: Path
) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage)
    path = tmp_path / document.storage_key[:2] / f"{document.storage_key[2:]}.blob"
    path.write_bytes(b"tampered")

    with pytest.raises(DocumentIntegrityMismatchError):
        DocumentReadingService(storage).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )


def test_malformed_stored_hash_is_an_integrity_failure(
    database: Session, tmp_path: Path
) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage)
    document.file_hash = "not-a-sha256-digest"
    database.commit()

    with pytest.raises(DocumentIntegrityMismatchError):
        DocumentReadingService(storage).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )


def test_missing_object_is_classified(database: Session, tmp_path: Path) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage)
    (tmp_path / document.storage_key[:2] / f"{document.storage_key[2:]}.blob").unlink()

    with pytest.raises(StoredObjectMissingError):
        DocumentReadingService(storage).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )


def test_inaccessible_object_is_reported_without_exposing_storage_details(
    database: Session, tmp_path: Path
) -> None:
    from contextlib import contextmanager

    local_storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, local_storage)

    class InaccessibleStorage:
        @contextmanager
        def open_read(self, _key: str):
            raise PermissionError("private filesystem detail")
            yield  # pragma: no cover

    with pytest.raises(StorageReadFailureError) as raised:
        DocumentReadingService(InaccessibleStorage()).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )
    assert "private filesystem detail" not in str(raised.value)


def test_rejects_invalid_and_traversal_storage_keys(database: Session, tmp_path: Path) -> None:
    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage)
    document.storage_key = "../outside"
    database.commit()

    with pytest.raises(InvalidStorageKeyError):
        DocumentReadingService(storage).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )
    with pytest.raises(ValueError, match="Invalid storage key"):
        storage.open_read("../outside").__enter__()


def test_rejects_symlinked_storage_shard(tmp_path: Path) -> None:
    storage_root = tmp_path / "storage"
    outside = tmp_path / "outside"
    storage_root.mkdir()
    outside.mkdir()
    key = "A" * 43
    try:
        (storage_root / key[:2]).symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation is not available: {exc}")

    storage = LocalFilesystemDocumentStorage(storage_root)
    with pytest.raises(DocumentStorageError):
        with storage.open_read(key):
            pytest.fail("unsafe symlinked storage shard was opened")


def test_enforces_configured_bound_with_bounded_reads(
    database: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.document_reading as reading

    storage = LocalFilesystemDocumentStorage(tmp_path)
    document, _ = _document(database, storage, content=b"x" * 100)
    sizes: list[int] = []
    tracked_streams = []
    original_read = reading._READ_BLOCK_BYTES
    monkeypatch.setattr(reading, "_READ_BLOCK_BYTES", 7)
    real_open = storage.open_read

    class TrackingStream:
        def __init__(self, context):
            self.context = context
            self.stream = None
            self.closed = False
            tracked_streams.append(self)

        def read(self, size: int = -1) -> bytes:
            sizes.append(size)
            return self.stream.read(size)

        def __enter__(self):
            self.stream = self.context.__enter__()
            return self

        def __exit__(self, *args):
            self.closed = True
            return self.context.__exit__(*args)

    class TrackingStorage:
        def open_read(self, key: str):
            return TrackingStream(real_open(key))

    assert original_read > 0
    with pytest.raises(StoredContentTooLargeError):
        DocumentReadingService(TrackingStorage(), max_bytes=20).read_verified(
            database,
            candidate_id=document.candidate_id,
            document_id=document.document_id,
        )
    assert sizes
    assert all(0 < size <= 7 for size in sizes)
    assert len(tracked_streams) == 1 and tracked_streams[0].closed
