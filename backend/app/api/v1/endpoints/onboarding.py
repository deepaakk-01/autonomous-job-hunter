"""Authenticated, candidate-scoped resume processing and fact review."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Callable, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from app.api.ai_admission import candidate_admission
from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.core.config import settings
from app.db.session import get_db
from app.llm.interface import ModelCallError
from app.models import CandidateDocument
from app.services.candidate_fact_extraction import CandidateFactExtractionError, CandidateFactExtractionService
from app.services.candidate_fact_persistence import (
    DEFAULT_STALE_AFTER, CandidateFactPersistenceService, ProcessingAdmissionError,
    ProcessingAlreadyActiveError, RecoveryFactHistoryError,
)
from app.services.candidate_fact_review import CandidateFactReviewService, FactNotFoundError, FactReviewConflictError, InvalidCorrectionValueError
from app.services.candidate_intelligence import ExperienceSummary, summarize_experience
from app.services.document_reading import DocumentReadError
from app.services.external_execution import Blocker, ExecutionDenied, ExternalExecutionAdmission
from app.services.resume_parsing import ResumeParsingError

router = APIRouter(prefix="/onboarding", tags=["onboarding"])


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_processing_authorized: bool = False


class ProcessResponse(BaseModel):
    parse_run_id: UUID
    status: str
    reused: bool
    fact_count: int


class RetryEmptyRequest(ProcessRequest):
    parse_run_id: UUID
    external_processing_authorized: StrictBool = False


class RunResponse(BaseModel):
    parse_run_id: UUID
    document_id: UUID
    status: str
    retry_empty_run_id: UUID | None = None


class EvidenceResponse(BaseModel):
    evidence_id: UUID
    document_id: UUID
    evidence_type: str
    page_number: int | None
    excerpt: str | None


class FactResponse(BaseModel):
    fact_id: UUID
    parse_run_id: UUID
    document_id: UUID
    fact_type: str
    fact_value: JsonValue
    verification_status: str
    supersedes_fact_id: UUID | None
    evidence: list[EvidenceResponse]


class FactListResponse(BaseModel):
    facts: list[FactResponse]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["confirm", "correct", "reject"]
    new_value: JsonValue | None = None
    review_note: str | None = None


class ReviewResponse(BaseModel):
    review_id: UUID
    fact_id: UUID
    action: str
    resulting_fact_id: UUID | None


class ProgressResponse(BaseModel):
    total: int
    pending: int
    confirmed: int
    rejected: int


def get_processing_service_factory(
    session: Session = Depends(get_db),
    admission: ExternalExecutionAdmission = Depends(candidate_admission),
) -> Callable[[], CandidateFactPersistenceService]:
    sessions = sessionmaker(bind=session.get_bind())
    return lambda: CandidateFactPersistenceService(
        CandidateFactExtractionService(None, config=settings), session_factory=sessions, admission=admission,
    )


@router.post("/process", response_model=ProcessResponse)
def process_current_master(
    payload: ProcessRequest,
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
    service_factory: Callable[[], CandidateFactPersistenceService] = Depends(get_processing_service_factory),
) -> ProcessResponse:
    return _process_current_master(payload, identity, session, service_factory)


@router.post("/process/retry-empty", response_model=ProcessResponse)
def retry_empty_processing(
    payload: RetryEmptyRequest,
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
    service_factory: Callable[[], CandidateFactPersistenceService] = Depends(get_processing_service_factory),
) -> ProcessResponse:
    return _process_current_master(payload, identity, session, service_factory, retry_empty_run_id=payload.parse_run_id)


def _process_current_master(
    payload: ProcessRequest,
    identity: AuthenticatedIdentity,
    session: Session,
    service_factory: Callable[[], CandidateFactPersistenceService],
    *,
    retry_empty_run_id: UUID | None = None,
) -> ProcessResponse:
    if not payload.external_processing_authorized or not settings.llm_external_processing_enabled:
        raise HTTPException(403, "External resume processing is not authorized")
    candidate_id = identity.candidate_profile.candidate_id
    document = session.scalar(select(CandidateDocument).where(
        CandidateDocument.candidate_id == candidate_id,
        CandidateDocument.is_current_master.is_(True),
        CandidateDocument.document_type == "master_resume",
    ))
    if document is None:
        raise HTTPException(409, "Current master resume is unavailable")
    document_id = document.document_id
    # Auth and lookup use the request session; release it before model I/O.
    session.rollback()
    session.close()
    try:
        service = service_factory()
        result = service.process(
            candidate_id=candidate_id, document_id=document_id,
            external_processing_authorized=True,
            retry_empty_run_id=retry_empty_run_id,
        )
    except RecoveryFactHistoryError:
        raise HTTPException(409, detail={"code": "resume_fact_history_exists"}) from None
    except ExecutionDenied as exc:
        if exc.blockers == (Blocker.EXECUTION_STALE,):
            status = 409
        elif exc.blockers == (Blocker.UNAUTHORIZED,):
            status = 403
        else:
            status = 503
        raise HTTPException(status, detail={
            "code": "resume_recovery_admission_unavailable" if retry_empty_run_id else "resume_admission_unavailable",
            "blockers": list(exc.blockers),
        }) from None
    except ProcessingAlreadyActiveError:
        if retry_empty_run_id is not None:
            raise HTTPException(409, detail={"code": "resume_processing_active"}) from None
        raise HTTPException(409, "Resume processing is unavailable for this document") from None
    except ProcessingAdmissionError:
        if retry_empty_run_id is not None:
            raise HTTPException(409, detail={"code": "resume_recovery_ineligible"}) from None
        raise HTTPException(409, "Resume processing is unavailable for this document") from None
    except (ResumeParsingError, CandidateFactExtractionError, ValueError):
        raise HTTPException(422, "Resume processing could not validate the document") from None
    except (ModelCallError, DocumentReadError, SQLAlchemyError, OSError):
        raise HTTPException(503, "Resume processing is temporarily unavailable") from None
    if retry_empty_run_id is not None and result.status == "interrupted":
        raise HTTPException(409, detail={"code": "resume_master_changed"})
    return ProcessResponse(
        parse_run_id=result.parse_run_id, status=result.status,
        reused=result.reused, fact_count=len(result.facts),
    )


@router.get("/processing", response_model=RunResponse | None)
def get_processing_run(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> RunResponse | None:
    run = CandidateFactReviewService.latest_run(
        session, candidate_id=identity.candidate_profile.candidate_id,
    )
    retry_empty_run_id = None
    if run is not None and (
        run.status != "started" or run.started_at <= datetime.now(UTC) - DEFAULT_STALE_AFTER
    ) and not CandidateFactPersistenceService.has_fact_history(session, run.document_id):
        completed = CandidateFactPersistenceService.latest_completed(session, run.document_id)
        if completed is not None:
            retry_empty_run_id = completed.parse_run_id
    return None if run is None else RunResponse(
        parse_run_id=run.parse_run_id, document_id=run.document_id, status=run.status,
        retry_empty_run_id=retry_empty_run_id,
    )


def _fact_response(record) -> FactResponse:
    return FactResponse(
        fact_id=record.fact_id, parse_run_id=record.parse_run_id,
        document_id=record.document_id, fact_type=record.fact_type,
        fact_value=record.fact_value, verification_status=record.verification_status,
        supersedes_fact_id=record.supersedes_fact_id,
        evidence=[EvidenceResponse(
            evidence_id=item.evidence_id, document_id=item.document_id,
            evidence_type=item.evidence_type, page_number=item.page_number,
            excerpt=item.excerpt,
        ) for item in record.evidence],
    )


@router.get("/facts", response_model=FactListResponse)
def list_current_facts(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> FactListResponse:
    records = CandidateFactReviewService.current_facts(
        session, candidate_id=identity.candidate_profile.candidate_id,
    )
    return FactListResponse(facts=[_fact_response(item) for item in records])


@router.post("/facts/{fact_id}/review", response_model=ReviewResponse, status_code=201)
def review_fact(
    fact_id: UUID,
    payload: ReviewRequest,
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> ReviewResponse:
    candidate_id = identity.candidate_profile.candidate_id
    user_id = identity.user.user_id
    try:
        review = CandidateFactReviewService().review(
            session, candidate_id=candidate_id, user_id=user_id,
            fact_id=fact_id, action=payload.action,
            new_value=payload.new_value, review_note=payload.review_note,
        )
    except FactNotFoundError:
        raise HTTPException(404, "Fact was not found") from None
    except InvalidCorrectionValueError:
        raise HTTPException(422, "Review value is invalid for this fact") from None
    except FactReviewConflictError:
        raise HTTPException(409, "Fact is no longer eligible for review") from None
    except SQLAlchemyError:
        raise HTTPException(503, "Fact review is temporarily unavailable") from None
    return ReviewResponse(
        review_id=review.review_id, fact_id=review.fact_id,
        action=review.action, resulting_fact_id=review.resulting_fact_id,
    )


@router.get("/progress", response_model=ProgressResponse)
def get_review_progress(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> ProgressResponse:
    return ProgressResponse(**CandidateFactReviewService.progress(
        session, candidate_id=identity.candidate_profile.candidate_id,
    ))


@router.get("/confirmed-facts", response_model=FactListResponse)
def list_confirmed_facts(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> FactListResponse:
    records = CandidateFactReviewService.current_facts(
        session, candidate_id=identity.candidate_profile.candidate_id,
        confirmed_only=True,
    )
    return FactListResponse(facts=[_fact_response(item) for item in records])


@router.get("/intelligence", response_model=ExperienceSummary)
def read_candidate_intelligence(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> ExperienceSummary:
    records = CandidateFactReviewService.current_facts(
        session, candidate_id=identity.candidate_profile.candidate_id, confirmed_only=True,
    )
    return summarize_experience((str(item.fact_id), item.fact_value) for item in records
                                if item.fact_type == "employment_experience")
