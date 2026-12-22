"""Candidate-scoped reading with bounded, verify-before-consume semantics."""
from __future__ import annotations

import hashlib
import hmac
import re
from tempfile import SpooledTemporaryFile
from typing import BinaryIO
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate_document import CandidateDocument
from app.storage.interface import DocumentStorage, DocumentStorageError
from app.storage.local_filesystem import LocalFilesystemDocumentStorage, is_valid_storage_key

_READ_BLOCK_BYTES = 64 * 1024
_SPOOL_MEMORY_BYTES = 1024 * 1024
_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DocumentReadError(RuntimeError):
    """Base class for safe internal document read failures."""


class DocumentNotFoundError(DocumentReadError):
    """The document is absent or does not belong to the requested candidate."""


class StoredObjectMissingError(DocumentReadError):
    pass


class InvalidStorageKeyError(DocumentReadError):
    pass


class StorageReadFailureError(DocumentReadError):
    pass


class StoredContentTooLargeError(DocumentReadError):
    pass


class DocumentIntegrityMismatchError(DocumentReadError):
    pass


class VerifiedDocument:
    """Verified bytes held in a bounded spool; never reopens the source object."""

    def __init__(self, *, document_id: UUID, mime_type: str | None, file_hash: str,
                 size: int, _spool: BinaryIO):
        self.document_id = document_id
        self.mime_type = mime_type
        self.file_hash = file_hash
        self.size = size
        self._spool = _spool

    @property
    def stream(self) -> BinaryIO:
        if self._spool.closed:
            raise ValueError("Verified document is closed")
        self._spool.seek(0)
        return self._spool

    def close(self) -> None:
        self._spool.close()

    def __enter__(self) -> "VerifiedDocument":
        if self._spool.closed:
            raise ValueError("Verified document is closed")
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class DocumentReadingService:
    """Read only a candidate-owned document and verify it before returning bytes."""

    def __init__(self, storage: DocumentStorage | None = None,
                 max_bytes: int | None = None):
        self._storage = storage or LocalFilesystemDocumentStorage(
            settings.document_storage_root
        )
        self._max_bytes = (
            settings.resume_upload_max_bytes if max_bytes is None else max_bytes
        )
        if self._max_bytes <= 0:
            raise ValueError("max_bytes must be positive")

    def read_verified(self, session: Session, *, candidate_id: UUID,
                      document_id: UUID) -> VerifiedDocument:
        document = session.scalar(
            select(CandidateDocument).where(
                CandidateDocument.document_id == document_id,
                CandidateDocument.candidate_id == candidate_id,
            )
        )
        if document is None:
            raise DocumentNotFoundError("Document was not found for this candidate")
        key = document.storage_key
        if not is_valid_storage_key(key):
            raise InvalidStorageKeyError("Document storage reference is invalid")

        spool = SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES, mode="w+b")
        digest = hashlib.sha256()
        size = 0
        try:
            try:
                source = self._storage.open_read(key)
                with source as stored:
                    while True:
                        block = stored.read(_READ_BLOCK_BYTES)
                        if not block:
                            break
                        if not isinstance(block, bytes):
                            raise StorageReadFailureError(
                                "Storage returned an invalid content stream"
                            )
                        size += len(block)
                        if size > self._max_bytes:
                            raise StoredContentTooLargeError(
                                "Stored document exceeds the configured read limit"
                            )
                        digest.update(block)
                        spool.write(block)
            except FileNotFoundError as exc:
                raise StoredObjectMissingError("Stored document is missing") from exc
            except ValueError as exc:
                raise InvalidStorageKeyError("Document storage reference is invalid") from exc
            except DocumentStorageError as exc:
                if isinstance(exc.__cause__, FileNotFoundError):
                    raise StoredObjectMissingError("Stored document is missing") from None
                raise StorageReadFailureError("Stored document could not be read") from None
            except OSError as exc:
                raise StorageReadFailureError("Stored document could not be read") from exc

            actual_hash = digest.hexdigest()
            expected_hash = document.file_hash
            if (
                not isinstance(expected_hash, str)
                or _SHA256_HEX_PATTERN.fullmatch(expected_hash) is None
                or not hmac.compare_digest(actual_hash, expected_hash)
            ):
                raise DocumentIntegrityMismatchError(
                    "Stored document failed integrity verification"
                )
            spool.seek(0)
            return VerifiedDocument(document_id=document.document_id,
                                    mime_type=document.mime_type,
                                    file_hash=actual_hash, size=size, _spool=spool)
        except Exception:
            spool.close()
            raise
