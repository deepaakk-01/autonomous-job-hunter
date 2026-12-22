from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.core.config import settings
from app.db.session import get_db
from app.services.resume_upload import (
    CandidateProfileNotFoundError, EmptyResumeError, ResumeTooLargeError,
    ResumeUploadService, UnsupportedResumeTypeError, UploadCleanupError,
)

router = APIRouter(prefix="/documents", tags=["documents"])


class ResumeCreated(BaseModel):
    document_id: UUID
    document_status: str


class BodyTooLarge(MultiPartException):
    pass


async def _bounded_body(request: Request) -> AsyncIterator[bytes]:
    # Allow framing and headers in addition to the service's exact file limit.
    remaining = settings.resume_upload_max_bytes + 64 * 1024
    async for chunk in request.stream():
        remaining -= len(chunk)
        if remaining < 0:
            raise BodyTooLarge("Upload exceeds size limit")
        yield chunk


@router.post("/resume", status_code=201, response_model=ResumeCreated,
             openapi_extra={"requestBody": {"required": True, "content": {
                 "multipart/form-data": {"schema": {"type": "object", "required": ["file"],
                     "properties": {"file": {"type": "string", "format": "binary"}}}}
             }}})
async def upload_resume(
    request: Request,
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db, use_cache=False),
) -> ResumeCreated:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Expected multipart/form-data")
    try:
        form = await MultiPartParser(request.headers, _bounded_body(request),
                                     max_files=1, max_fields=0).parse()
    except BodyTooLarge:
        raise HTTPException(413, "Resume exceeds the upload limit") from None
    except MultiPartException:
        raise HTTPException(422, "Expected one file field named file") from None

    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "Expected one file field named file")
        def persist() -> ResumeCreated:
            document = ResumeUploadService().upload_master_resume(
                session, candidate_id=identity.candidate_profile.candidate_id,
                filename=file.filename or "", stream=file.file, document_status="uploaded",
            )
            return ResumeCreated(document_id=document.document_id, document_status=document.document_status)

        return await run_in_threadpool(persist)
    except ResumeTooLargeError:
        raise HTTPException(413, "Resume exceeds the upload limit") from None
    except EmptyResumeError:
        raise HTTPException(422, "Resume file is empty") from None
    except UnsupportedResumeTypeError:
        raise HTTPException(415, "Expected a PDF or DOCX resume") from None
    except CandidateProfileNotFoundError:
        raise HTTPException(403, "Candidate profile unavailable") from None
    except (SQLAlchemyError, OSError, UploadCleanupError):
        raise HTTPException(503, "Resume could not be stored") from None
    finally:
        await form.close()
