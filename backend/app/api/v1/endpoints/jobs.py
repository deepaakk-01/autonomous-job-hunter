"""Authenticated synchronous discovery and candidate-owned saved results."""

from datetime import datetime
from threading import BoundedSemaphore
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.job_discovery import DiscoveryMetrics, RolesRequired
from app.agents.job_matching import JobComparison
from app.agents.job_search import SearchBusy, SearchReadiness, SearchResult
from app.agents.job_validation import Inputs, MAX_VALIDATION_JOBS, ValidationResult, ValidationStale, ValidationUnavailable, validate_jobs
from app.agents.role_context import PostgresRoleContext
from app.api.ai_admission import candidate_admission
from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.core.config import settings
from app.db.session import get_db
from app.integrations.job_boards import PublicBoards, SourceReport
from app.integrations.job_verification import PublicPostingVerifier
from app.services.discovery_persistence import DiscoveryUnavailable, read_discovery, run_discovery
from app.services.external_execution import ExternalExecutionAdmission
from app.services.job_match_store import JobMatchStore, evaluate_saved_jobs
from app.services.job_requirement_analysis import configuration
from app.services.job_requirement_review import DraftSave, FinalizeReview, ReviewPreview, ReviewSummary, partial_analysis, review_preview
from app.services.job_review_store import read_reviews, review_summary, stored_baseline, stored_request, write_review
from app.services.job_search import JobSearch
from app.services.job_validation_store import JobValidationStore

router = APIRouter(prefix="/jobs", tags=["jobs"])
_discovery_slot = BoundedSemaphore(1)
Identity = Annotated[AuthenticatedIdentity, Depends(require_authenticated_identity)]
Database = Annotated[Session, Depends(get_db)]
Admission = Annotated[ExternalExecutionAdmission, Depends(candidate_admission)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]
Limit = Annotated[int, Query(ge=1, le=60)]


class SavedJob(BaseModel):
    job_id: UUID
    job_title: str
    company_name: str
    description: str
    location_text: str | None
    source_work_mode: str | None
    source_employment_type: str | None
    source_key: str
    source_url: str
    apply_url: str | None
    retrieved_at: datetime
    posted_at: datetime | None
    source_updated_at: datetime | None
    listing_status: Literal["uncertain", "verified_open", "unavailable"]
    source_status: str
    is_current: bool
    match_reason: str | None = None


class JobPage(BaseModel):
    jobs: list[SavedJob]
    total: int


class RunSummary(BaseModel):
    run_id: UUID
    profile_version: int
    status: Literal["started", "completed", "partial", "failed", "interrupted"]
    started_at: datetime
    completed_at: datetime | None
    error_code: str | None
    is_current: bool


class HistoryPage(BaseModel):
    runs: list[RunSummary]
    total: int


class SourceOutcome(BaseModel):
    source_key: str
    source_name: str
    status: Literal["pending", "completed", "partial", "failed", "interrupted"]
    result_count: int
    error_code: str | None
    executed_at: datetime | None


class RunDetail(RunSummary, JobPage):
    sources: list[SourceOutcome]


class DiscoveryExecution(RunDetail):
    diagnostics: list[SourceReport] = []
    metrics: DiscoveryMetrics | None
    duplicate_count: int
    result_limit_reached: bool


class ValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_ids: list[UUID] = Field(min_length=1, max_length=MAX_VALIDATION_JOBS)

    @field_validator("job_ids")
    @classmethod
    def unique_jobs(cls, jobs: list[UUID]) -> list[UUID]:
        if len(set(jobs)) != len(jobs):
            raise ValueError("Select each job only once")
        return jobs


class ValidationResponse(BaseModel):
    jobs: list[ValidationResult]


class AnalysisRequest(ValidationRequest):
    external_processing_authorized: StrictBool


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_processing_authorized: StrictBool


class MatchResponse(BaseModel):
    jobs: list[JobComparison]


class MatchRequest(ValidationRequest):
    review_id: UUID | None = None

    @model_validator(mode="after")
    def single_review_job(self):
        if self.review_id is not None and len(self.job_ids) != 1:
            raise ValueError("A reviewed version is selected for exactly one job")
        return self


class ReviewHistory(BaseModel):
    reviews: list[ReviewSummary]
    total: int
    evidence: dict | None = None


class MatchPage(MatchResponse):
    total: int


def _search_service(identity: AuthenticatedIdentity, session: Session, admission: ExternalExecutionAdmission) -> JobSearch:
    user_id, candidate_id = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    return JobSearch(engine, user_id, candidate_id, admission, _discovery_slot)


@router.get("/search/readiness", response_model=SearchReadiness)
def search_readiness(response: Response, identity: Identity, session: Database, admission: Admission):
    search = _search_service(identity, session, admission)
    try:
        result = search.readiness(search.context())
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_search_unavailable"}) from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/search", response_model=SearchResult)
def start_search(payload: SearchRequest, response: Response, identity: Identity, session: Database, admission: Admission):
    search = _search_service(identity, session, admission)
    try:
        result = search.run(authorized=payload.external_processing_authorized)
    except SearchBusy:
        raise HTTPException(409, detail={"code": "job_search_busy"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_search_unavailable"}) from None
    response.headers["Cache-Control"] = "no-store"
    return result


def _read(response: Response, identity: AuthenticatedIdentity, session: Session, kind: str,
          *, key: UUID | None = None, offset: int = 0, limit: int = 25):
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    try:
        result = read_discovery(engine, user, candidate, kind, key=key, offset=offset, limit=limit)
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_discovery_unavailable"}) from None
    if result is None:
        raise HTTPException(404, detail={"code": "discovery_record_not_found"})
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("", response_model=JobPage)
def list_saved_jobs(response: Response, identity: Identity, session: Database, offset: Offset = 0, limit: Limit = 25):
    return _read(response, identity, session, "current", offset=offset, limit=limit)


@router.get("/discovery-runs", response_model=HistoryPage)
def list_discovery_runs(response: Response, identity: Identity, session: Database, offset: Offset = 0, limit: Limit = 25):
    return _read(response, identity, session, "history", offset=offset, limit=limit)


@router.get("/discovery-runs/{run_id}", response_model=RunDetail)
def get_discovery_run(run_id: UUID, response: Response, identity: Identity, session: Database,
                      offset: Offset = 0, limit: Limit = 25):
    return _read(response, identity, session, "run", key=run_id, offset=offset, limit=limit)


def _match_reader(identity: AuthenticatedIdentity, session: Session) -> JobMatchStore:
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    config, digest = configuration(settings)
    return JobMatchStore(engine, user, candidate, config, digest)


@router.get("/matches", response_model=MatchPage)
def list_matches(response: Response, identity: Identity, session: Database,
                 view: Literal["current", "history"] = "current", offset: Offset = 0, limit: Limit = 25):
    response.headers["Cache-Control"] = "no-store"
    try:
        return _match_reader(identity, session).read(view, offset=offset, limit=limit)
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_matching_unavailable"}) from None


@router.get("/matches/{match_id}", response_model=JobComparison)
def match_detail(match_id: UUID, response: Response, identity: Identity, session: Database):
    try:
        rows = _match_reader(identity, session).read("ids", ids=[match_id], limit=1)["jobs"]
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_matching_unavailable"}) from None
    if not rows:
        raise HTTPException(404, detail={"code": "match_job_not_available"})
    response.headers["Cache-Control"] = "no-store"
    return rows[0]


@router.get("/{job_id}", response_model=SavedJob)
def get_saved_job(job_id: UUID, response: Response, identity: Identity, session: Database):
    return _read(response, identity, session, "job", key=job_id, limit=1)


def _review_requirements(job_id: UUID, response: Response, identity: AuthenticatedIdentity, session: Session,
                         payload: DraftSave | FinalizeReview | None = None, *, action: str = "load",
                         review_id: UUID | None = None) -> ReviewPreview:
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    store = JobValidationStore(engine, user, candidate)
    config, digest = configuration(settings)
    try:
        with Session(engine) as reader, reader.begin():
            if action in {"load", "preview"}:
                reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            listing = store.context(reader, job_id)
            if (listing is None or not listing.is_current or listing.listing_snapshot_id is None
                    or listing.listing_status == "unavailable" or listing.source_status in {"invalid", "expired", "fake"}):
                raise HTTPException(404, detail={"code": "requirement_review_job_not_available"})
            profile = PostgresRoleContext.read(reader, candidate)
            if profile is None:
                raise HTTPException(404, detail={"code": "requirement_review_job_not_available"})
            if payload and (payload.listing_snapshot_id != listing.listing_snapshot_id or payload.configuration_hash != digest):
                raise ValidationStale
            requested = payload.review_id if payload else review_id
            row = None
            if requested is not None or action == "load":
                rows = read_reviews(reader, user, candidate, job_id, review=requested,
                                    snapshot=None if requested else listing.listing_snapshot_id,
                                    digest=None if requested else digest, limit=1)["reviews"]
                row = rows[0] if rows else None
            if requested and row is None:
                raise ValidationUnavailable
            if row and (review_summary(row, listing, digest).stale or (payload and
                    (row["edit_version"] != payload.edit_version or row["review_status"] != "draft"))):
                raise ValidationStale
            baseline = stored_baseline(row, listing, config) if row else partial_analysis(user, candidate, listing, digest)
            submission = stored_request(row) if row and action in {"load", "finalize"} else payload
            result = review_preview(listing, digest, profile, baseline, submission)
            if action in {"save", "finalize"}:
                findings = [code for passage in result.passages for code in passage.findings]
                if findings or (action == "finalize" and not result.review_checks_passed):
                    raise HTTPException(422, detail={"code": "requirement_review_checks_failed", "findings": sorted(set(findings))})
                operation = "finalize" if action == "finalize" else "update" if row else "create"
                row = write_review(reader, user, candidate, listing, config, result, baseline, action=operation,
                                   review=requested, edit=payload.edit_version)
            if row:
                result.persisted = review_summary(row, listing, digest)
                if row["review_status"] == "validated":
                    for passage in result.passages:
                        if passage.groups:
                            passage.provenance = "human_reviewed"
    except ValidationUnavailable:
        raise HTTPException(404, detail={"code": "requirement_review_job_not_available"}) from None
    except ValidationStale:
        raise HTTPException(409, detail={"code": "requirement_review_inputs_changed"}) from None
    except (SQLAlchemyError, ValidationError):
        raise HTTPException(503, detail={"code": "requirement_review_unavailable"}) from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/{job_id}/requirement-review", response_model=ReviewPreview)
def get_requirement_review(job_id: UUID, response: Response, identity: Identity, session: Database,
                           review_id: UUID | None = None):
    return _review_requirements(job_id, response, identity, session, review_id=review_id)


@router.post("/{job_id}/requirement-review", response_model=ReviewPreview)
def preview_requirement_review(job_id: UUID, payload: DraftSave, response: Response,
                               identity: Identity, session: Database):
    return _review_requirements(job_id, response, identity, session, payload, action="preview")


@router.post("/{job_id}/requirement-review/draft", response_model=ReviewPreview)
def save_requirement_review(job_id: UUID, payload: DraftSave, response: Response, identity: Identity, session: Database):
    return _review_requirements(job_id, response, identity, session, payload, action="save")


@router.post("/{job_id}/requirement-review/finalize", response_model=ReviewPreview)
def finalize_requirement_review(job_id: UUID, payload: FinalizeReview, response: Response, identity: Identity, session: Database):
    if not payload.confirm:
        raise HTTPException(422, detail={"code": "requirement_review_confirmation_required"})
    return _review_requirements(job_id, response, identity, session, payload, action="finalize")


@router.get("/{job_id}/requirement-review/history", response_model=ReviewHistory)
def requirement_review_history(job_id: UUID, response: Response, identity: Identity, session: Database,
                               review_id: UUID | None = None, offset: Offset = 0, limit: Limit = 25):
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    store = JobValidationStore(engine, user, candidate)
    _, digest = configuration(settings)
    try:
        with Session(engine) as reader, reader.begin():
            reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            listing = store.context(reader, job_id, history=True)
            if listing is None:
                raise ValidationUnavailable
            history = read_reviews(reader, user, candidate, job_id, review=review_id, offset=offset, limit=limit)
            rows = history["reviews"]
            if review_id and not rows:
                raise ValidationUnavailable
            evidence = rows[0]["review_evidence"] if review_id else None
            result = ReviewHistory(reviews=[review_summary(row, listing, digest) for row in rows],
                                   total=history["total"], evidence=evidence)
    except ValidationUnavailable:
        raise HTTPException(404, detail={"code": "requirement_review_job_not_available"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "requirement_review_unavailable"}) from None
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/validate", response_model=ValidationResponse)
def validate_saved_jobs(payload: ValidationRequest, response: Response, identity: Identity, session: Database):
    return _validation(payload, response, identity, session)


@router.post("/analyze", response_model=ValidationResponse)
def analyze_saved_jobs(payload: AnalysisRequest, response: Response, identity: Identity, session: Database, admission: Admission):
    return _validation(payload, response, identity, session, admission=admission,
                       authorized=payload.external_processing_authorized)


@router.post("/validation-results", response_model=ValidationResponse)
def read_validation_results(payload: ValidationRequest, response: Response, identity: Identity, session: Database):
    return _validation(payload, response, identity, session, read_only=True)


@router.post("/match", response_model=MatchResponse)
def match_saved_jobs(payload: MatchRequest, response: Response, identity: Identity, session: Database):
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    try:
        results = evaluate_saved_jobs(engine, user, candidate, payload.job_ids, review_id=payload.review_id)
    except ValidationUnavailable:
        raise HTTPException(404, detail={"code": "match_job_not_available"}) from None
    except ValidationStale:
        raise HTTPException(409, detail={"code": "match_inputs_changed"}) from None
    except (SQLAlchemyError, ValidationError):
        raise HTTPException(503, detail={"code": "job_matching_unavailable"}) from None
    response.headers["Cache-Control"] = "no-store"
    return MatchResponse(jobs=results)


def _validation(payload: ValidationRequest, response: Response, identity: AuthenticatedIdentity, session: Session,
                *, admission: ExternalExecutionAdmission | None = None, authorized: bool = False, read_only: bool = False):
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    if not read_only and not _discovery_slot.acquire(blocking=False):
        raise HTTPException(409, detail={"code": "job_validation_busy"})
    store = JobValidationStore(engine, user, candidate)

    def load() -> Inputs:
        with Session(engine) as reader, reader.begin():
            reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            profile = PostgresRoleContext.read(reader, candidate)
            jobs = tuple(store.context(reader, job, history=read_only) for job in payload.job_ids)
            if profile is None or any(job is None for job in jobs):
                raise ValidationUnavailable
            return Inputs(profile, jobs)

    try:
        if read_only:
            inputs = load()
            results = store.saved(inputs)
            if inputs != load():
                raise ValidationStale
        else:
            def enrich(inputs, checks, results):
                return store.enrich(inputs, checks, results, admission=admission, authorized=authorized)

            with httpx.Client(timeout=httpx.Timeout(4, connect=3), follow_redirects=False, trust_env=False) as client:
                results = validate_jobs(load, PublicPostingVerifier(client, deadline=monotonic() + 20), store.record, enrich)
        response.headers["Cache-Control"] = "no-store"
        return ValidationResponse(jobs=results)
    except ValidationUnavailable:
        raise HTTPException(404, detail={"code": "validation_job_not_available"}) from None
    except ValidationStale:
        raise HTTPException(409, detail={"code": "validation_inputs_changed"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "job_validation_unavailable"}) from None
    finally:
        if not read_only:
            _discovery_slot.release()


@router.post("/discover", response_model=DiscoveryExecution)
def discover_jobs(response: Response, identity: Identity, session: Database):
    user, candidate = identity.user.user_id, identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.close()
    if not _discovery_slot.acquire(blocking=False):
        raise HTTPException(409, detail={"code": "job_discovery_busy"})
    try:
        with httpx.Client(timeout=httpx.Timeout(4, connect=3), follow_redirects=False, trust_env=False) as client:
            result = run_discovery(engine, user, candidate, PublicBoards(client, deadline=monotonic() + 45))
        response.headers["Cache-Control"] = "no-store"
        return result
    except RolesRequired:
        raise HTTPException(409, detail={"code": "current_roles_required"}) from None
    except DiscoveryUnavailable as failure:
        status = 503 if failure.code == "job_sources_unavailable" else 409
        raise HTTPException(status, detail={"code": failure.code}) from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, detail={"code": "job_discovery_unavailable"}) from None
    finally:
        _discovery_slot.release()
