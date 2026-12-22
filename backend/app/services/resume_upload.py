from __future__ import annotations

import hashlib
import io
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.candidate_document import CandidateDocument
from app.models.candidate_profile import CandidateProfile
from app.storage.interface import DocumentStorage, DocumentStorageError
from app.storage.local_filesystem import LocalFilesystemDocumentStorage

_CHUNK_BYTES = 64 * 1024
_PDF_MIME = "application/pdf"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ResumeUploadError(ValueError):
    """Base class for expected upload validation failures."""


class UnsupportedResumeTypeError(ResumeUploadError):
    pass


class EmptyResumeError(ResumeUploadError):
    pass


class ResumeTooLargeError(ResumeUploadError):
    pass


class CandidateProfileNotFoundError(ResumeUploadError):
    pass


class UploadTransactionActiveError(ResumeUploadError):
    pass


class UploadCleanupError(RuntimeError):
    """Upload failed and its stored object could not be removed."""


@dataclass(frozen=True)
class ResumeFileInfo:
    mime_type: str
    size: int


def inspect_resume_file(stream: BinaryIO, filename: str, max_bytes: int) -> ResumeFileInfo:
    """Validate PDF/DOCX content and size; filename is used only as a type hint."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    suffix = Path(filename).suffix.lower()
    try:
        stream.seek(0, io.SEEK_END)
        size = stream.tell()
        stream.seek(0)
    except (AttributeError, OSError) as exc:
        raise ResumeUploadError("Resume stream must be seekable") from exc
    if size == 0:
        raise EmptyResumeError("Resume file is empty")
    if size > max_bytes:
        raise ResumeTooLargeError("Resume file exceeds the configured size limit")

    if suffix == ".pdf":
        signature = stream.read(5)
        stream.seek(0)
        if signature != b"%PDF-":
            raise UnsupportedResumeTypeError("File content does not match PDF type")
        return ResumeFileInfo(_PDF_MIME, size)

    if suffix == ".docx":
        try:
            with zipfile.ZipFile(stream) as archive:
                # Bound decompression as well as the compressed upload.
                for member in ("[Content_Types].xml", "word/document.xml"):
                    if archive.getinfo(member).file_size > max_bytes:
                        raise ResumeTooLargeError("Expanded DOCX part exceeds the size limit")
                content_types = archive.read("[Content_Types].xml")
                with archive.open("word/document.xml") as document:
                    while document.read(_CHUNK_BYTES):
                        pass  # Consume to verify the member CRC without retaining its contents.
            if b"wordprocessingml.document" not in content_types:
                raise UnsupportedResumeTypeError("File content does not match DOCX type")
        except (zipfile.BadZipFile, KeyError, OSError, EOFError, RuntimeError, zlib.error) as exc:
            raise UnsupportedResumeTypeError("File content is not a valid DOCX document") from exc
        finally:
            stream.seek(0)
        return ResumeFileInfo(_DOCX_MIME, size)

    raise UnsupportedResumeTypeError("Only PDF and DOCX resume files are supported")


class ResumeUploadService:
    """Trusted internal master-resume storage and metadata persistence service.

    Candidate IDs must come from trusted application code. No public endpoint
    should pass through a client-supplied candidate ID without authorization.
    """

    def __init__(
        self,
        storage: DocumentStorage | None = None,
        max_bytes: int | None = None,
    ) -> None:
        self._storage = storage or LocalFilesystemDocumentStorage(settings.document_storage_root)
        self._max_bytes = (
            settings.resume_upload_max_bytes if max_bytes is None else max_bytes
        )
        if self._max_bytes <= 0:
            raise ValueError("max_bytes must be positive")

    def upload_master_resume(
        self,
        session: Session,
        *,
        candidate_id: UUID,
        filename: str,
        stream: BinaryIO,
        document_status: str,
    ) -> CandidateDocument:
        """Store a new immutable master revision; status is supplied by caller.

        The service owns the transaction and rejects an already active session
        transaction so a successful commit cannot accidentally be rolled back
        by caller code without corresponding object cleanup.
        """
        if session.in_transaction():
            raise UploadTransactionActiveError("Upload service requires an idle session")
        info = inspect_resume_file(stream, filename, self._max_bytes)
        digest = hashlib.sha256()

        def chunks() -> Iterator[bytes]:
            while block := stream.read(_CHUNK_BYTES):
                digest.update(block)
                yield block

        storage_key = self._storage.store(chunks())
        try:
            if stream.tell() != info.size:
                raise ResumeUploadError("Resume stream size changed while being stored")
            if not document_status:
                raise ValueError("document_status must be supplied by trusted caller")

            with session.begin():
                candidate = session.scalar(
                    select(CandidateProfile)
                    .where(CandidateProfile.candidate_id == candidate_id)
                    .with_for_update()
                )
                if candidate is None:
                    raise CandidateProfileNotFoundError("Candidate profile does not exist")

                previous = session.scalars(
                    select(CandidateDocument)
                    .where(
                        CandidateDocument.candidate_id == candidate_id,
                        CandidateDocument.is_current_master.is_(True),
                    )
                    .with_for_update()
                ).all()
                for old_master in previous:
                    old_master.is_current_master = False

                document = CandidateDocument(
                    document_id=uuid4(),
                    candidate_id=candidate_id,
                    parent_document_id=None,
                    document_type="master_resume",
                    storage_key=storage_key,
                    file_hash=digest.hexdigest(),
                    mime_type=info.mime_type,
                    document_status=document_status,
                    is_current_master=True,
                    is_immutable=True,
                    created_at=datetime.now(UTC),
                )
                session.add(document)
            return document
        except Exception:
            try:
                self._storage.delete(storage_key)
            except (DocumentStorageError, OSError, ValueError):
                # Report cleanup failure without exposing the key or contents.
                raise UploadCleanupError(
                    "Resume upload failed and stored-object cleanup also failed"
                ) from None
            raise
