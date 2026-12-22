"""Candidate-owned Job Hunt, application review and manual handoff."""

from base64 import b64decode
from datetime import UTC, datetime
import logging
from threading import BoundedSemaphore
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.discovery_terms import match_reason
from app.agents.job_discovery import Context, discover, plan_terms, select_boards
from app.agents.job_hunt import HuntPreferences, SearchRole, run_hunt, source_role_hints
from app.agents.role_context import PostgresRoleContext
from app.api.ai_admission import candidate_admission
from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.db.session import get_db
from app.integrations.job_boards import BOARDS, Listing, PublicBoards
from app.integrations.application_availability import ApplicationVerifier
from app.integrations.hunt_sources import HuntSources, source_name
from app.services.application_documents import FILES, TEMPLATE_VERSION, profile_highlights
from app.services.ai_tailoring import choose_evidence
from app.services.application_packages import (
    StaleApplicationSelection, approve_packages, persist_package, read_packages, read_versions,
    record_application_availability,
)
from app.services.document_reading import DocumentReadError
from app.services.candidate_resume import SourceLink, candidate_resume, repository_url, web_url
from app.services.external_execution import ExecutionScope, ExternalExecutionAdmission
from app.services.resume_parsing import ResumeParsingError, ResumeParsingService
from app.services.role_suggestions import current_roles
from app.services.hunt_eligibility import country_for
from app.services.hunt_search_plan import plan_search
from app.services.hunt_memory import application_status, availability_evidence, memory, posting_identity
from app.services.resume_skills import named_skills

router = APIRouter(tags=["job hunt"])
Identity = Annotated[AuthenticatedIdentity, Depends(require_authenticated_identity)]
Database = Annotated[Session, Depends(get_db)]
Admission = Annotated[ExternalExecutionAdmission, Depends(candidate_admission)]
Preference = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
_SLOTS = BoundedSemaphore(2)
_LOGGER = logging.getLogger("autonomous_job_hunter")


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Preference = ""
    location: Preference = ""
    work_mode: Literal["", "remote", "hybrid", "on-site"] = ""
    employment_type: Literal["", "full-time", "part-time", "internship", "contract"] = ""
    relocation: Literal["", "yes", "no"] = ""
    current_location: Preference = ""
    external_processing_authorized: StrictBool = False
    regenerate_application_id: UUID | None = None
    profile_links: dict[Literal["LinkedIn", "GitHub", "Portfolio"], Annotated[str, StringConstraints(max_length=600)]] = Field(default_factory=dict)
    project_links: dict[Preference, Annotated[str, StringConstraints(max_length=600)]] = Field(default_factory=dict, max_length=12)

    @model_validator(mode="after")
    def validate_links(self):
        for label, value in self.profile_links.items():
            parsed = candidate_resume("", (SourceLink(value, label),))
            if not web_url(value) or label not in parsed.profiles:
                raise ValueError("Supply a valid profile or portfolio URL")
        if any(not repository_url(value) for value in self.project_links.values()):
            raise ValueError("Supply a GitHub repository URL for the selected project")
        return self


class HuntSummary(BaseModel):
    roles: list[str]
    sources_checked: int
    sources_incomplete: int
    discovered: int
    checked: int
    verified: int
    known_disqualifications: int
    applications: list[UUID]
    preparation_failures: int
    preparation_failure_reasons: dict[Literal["document_rendering", "one_page_limit", "persistence"], int]
    eligibility_review: list[dict]
    sources_succeeded: int = 0
    duplicates: int = 0
    coverage: dict[str, int] = Field(default_factory=dict)
    shortlist: list[dict] = Field(default_factory=list)


class ProfileSummary(BaseModel):
    has_resume: bool
    readable: bool
    suggested_roles: list[str]
    saved_roles: list[str]
    confirmed_fact_count: int
    location: str = ""
    resume_highlights: dict[str, list[str]] = Field(default_factory=dict)
    projects: list[str] = Field(default_factory=list)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    snapshot_id: UUID
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: StrictBool
    packages: list[Selection] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def unique_applications(self):
        if not self.confirmed:
            raise ValueError("Explicit approval is required")
        if len({item.application_id for item in self.packages}) != len(self.packages):
            raise ValueError("Select each application once")
        return self


class ApplicationCard(Selection):
    model_config = ConfigDict(extra="ignore")
    company: str
    title: str
    location: str | None
    listing_url: str
    destination: str | None = None
    relevance: list[str]
    relevance_explanation: str | None = None
    source_name: str | None = None
    source_expired: bool = False
    application_availability: Literal["open", "closed", "expired", "unverified"] = "unverified"
    availability_evidence: str | None = None
    selection_removed: bool = False
    gaps: list[str]
    resume_text: str
    cover_letter_text: str
    checked_at: datetime
    updated_at: datetime
    status: Literal["ready_for_approval", "awaiting_action", "submitted", "historical"]
    submitted_at: datetime | None
    current_resume: bool
    tailoring_mode: Literal["ai_tailored", "ai_assisted", "deterministic"] = "deterministic"
    template_version: str | None = None
    is_latest: bool
    snapshot_version: int
    generated_at: datetime
    resume_preview: list[dict] = Field(default_factory=list)
    cover_letter_preview: list[dict] = Field(default_factory=list)


def _owner(identity: AuthenticatedIdentity) -> tuple[UUID, UUID]:
    return identity.user.user_id, identity.candidate_profile.candidate_id


def _read_hunt_resume(session: Session, candidate: UUID, master: UUID) -> str:
    parsed = ResumeParsingService().parse_document(session, candidate_id=candidate, document_id=master)
    # A PDF ToUnicode map can emit ASCII DELETE. It has no text glyph and
    # does not belong in the generated copy or in the local search input.
    return parsed.extracted_text.replace("\x7f", "")


def _card(row: dict, observation: dict | None = None) -> ApplicationCard:
    fresh = row["is_latest"] and row["package"].get("template_version") == TEMPLATE_VERSION
    handoff = fresh and row["current_resume"] and row["preparation_status"] == "manual_handoff"
    status = "submitted" if row["submitted_at"] else "awaiting_action" if handoff else "ready_for_approval"
    if not fresh or row.get("source_expired") or row.get("selection_removed"):
        status = "historical"
        handoff = False
    availability = application_status(observation, datetime.now(UTC)) if observation else "unverified"
    if row.get("source_expired"):
        availability = "expired"
    return ApplicationCard.model_validate({
        **row, **{key: row["package"][key] for key in (
            "company", "title", "location", "listing_url", "relevance", "gaps",
            "resume_text", "cover_letter_text", "checked_at",
        )},
        "status": status, "destination": row["package"]["destination"] if handoff and availability == "open" else None,
        "application_availability": availability,
        "availability_evidence": ((observation or {}).get("check") or {}).get("evidence"),
        **{key: row["package"][key] for key in ("tailoring_mode", "resume_preview", "cover_letter_preview", "template_version",
                                               "relevance_explanation", "source_name")
           if key in row["package"]},
    })


def _package_listing(package: dict) -> Listing:
    return Listing(source_key=package["source_key"], external_job_id=package["external_job_id"],
                   source_url=package["listing_url"], apply_url=package.get("destination"),
                   company_name=package["company"], job_title=package["title"], location_text=package["location"],
                   expires_at=package.get("expires_at"), description="", retrieved_at=package["checked_at"])


@router.get("/job-hunt/profile")
def view_hunt_profile(response: Response, identity: Identity, session: Database) -> ProfileSummary:
    response.headers["Cache-Control"] = "no-store"
    user, candidate = _owner(identity)
    snapshot = PostgresRoleContext.read(session, candidate)
    if snapshot is None:
        return ProfileSummary(has_resume=False, readable=False, suggested_roles=[], saved_roles=[],
                              confirmed_fact_count=0)
    roles = current_roles(session, user_id=user, candidate_id=candidate)
    try:
        excerpt = _read_hunt_resume(session, candidate, snapshot.master_id)
    except (DocumentReadError, ResumeParsingError):
        excerpt = ""
    return ProfileSummary(
        has_resume=True, readable=bool(excerpt.strip()),
        suggested_roles=[role.role_title for role in source_role_hints(excerpt)],
        saved_roles=[role.role_title for role in roles], confirmed_fact_count=len(snapshot.facts),
        resume_highlights=profile_highlights(excerpt),
        location=candidate_resume(excerpt).location,
        projects=list(dict.fromkeys(item.title for item in candidate_resume(excerpt).projects))[:12],
    )


@router.post("/job-hunt")
def start_hunt(payload: Preferences, response: Response, identity: Identity, session: Database,
               admission: Admission) -> HuntSummary:
    response.headers["Cache-Control"] = "no-store"
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, detail={"code": "job_hunt_busy"})
    try:
        return _start(payload, session, *_owner(identity), admission)
    finally:
        _SLOTS.release()


def _start(payload: Preferences, session: Session, user: UUID, candidate: UUID,
           admission: ExternalExecutionAdmission) -> HuntSummary:
    snapshot = PostgresRoleContext.read(session, candidate)
    if snapshot is None:
        raise HTTPException(409, detail={"code": "master_resume_required"})
    stored = current_roles(session, user_id=user, candidate_id=candidate)
    try:
        parsed = ResumeParsingService(include_links=True).parse_document(
            session, candidate_id=candidate, document_id=snapshot.master_id,
        )
        resume = parsed.extracted_text.replace("\x7f", "")
    except (DocumentReadError, ResumeParsingError):
        raise HTTPException(422, detail={"code": "resume_unreadable"}) from None
    if not resume.strip() or len(resume) > 36_000 or len(resume.splitlines()) > 280:
        raise HTTPException(422, detail={"code": "resume_unreadable"})
    profile = candidate_resume(resume, tuple(SourceLink(url, label) for url, label in parsed.source_links))
    if payload.current_location:
        profile.location = payload.current_location
    for label, value in payload.profile_links.items():
        profile.profiles[label] = web_url(value)
    for title, value in payload.project_links.items():
        matches = [project for project in profile.projects if project.title == title]
        if len(matches) != 1:
            raise HTTPException(422, detail={"code": "unrecognized_project"})
        matches[0].repo = repository_url(value)
    specific = None
    if payload.regenerate_application_id is not None:
        matching = read_packages(session, user, candidate, application=payload.regenerate_application_id)
        if not matching or matching[0]["submitted_at"] is not None:
            raise HTTPException(404, detail={"code": "regeneration_unavailable"})
        old = matching[0]["package"]
        if not profile.location:
            profile.location = old.get("candidate_search_location", "")
        if old.get("master_id") == str(snapshot.master_id):
            for label, value in old.get("profile_links", {}).items():
                if web_url(value):
                    profile.profiles.setdefault(label, value)
            for project in profile.projects:
                previous = repository_url(old.get("project_links", {}).get(project.title, ""))
                if previous and not project.repo:
                    project.repo = previous
        specific = Listing(source_key=old["source_key"], source_url=old["listing_url"],
                           external_job_id=old["external_job_id"], company_name=old["company"], job_title=old["title"],
                           location_text=old["location"], description="", retrieved_at=datetime.now(UTC))
    direction = payload.role or (specific.job_title if specific else "")
    roles = ((SearchRole(direction),) if direction else
             tuple(SearchRole(role.role_title, role.suggested_search_terms) for role in stored)
             or source_role_hints(resume))
    if not roles:
        raise HTTPException(422, detail={"code": "target_role_needed"})
    bind = session.get_bind()
    session.rollback()  # Never hold an authentication/read transaction over public requests.
    checked_postings = {}

    def persist(posting: dict, package: dict) -> UUID | None:
        package["candidate_search_location"] = profile.location
        if specific:
            package["regenerate"] = True
        try:
            with Session(bind) as writer, writer.begin():
                application_id = persist_package(writer, user, candidate, snapshot.master_id, posting, package)
                if application_id is not None:
                    versions = read_packages(writer, user, candidate, application=application_id)
                    if not versions or versions[0]["package"].get("template_version") != package.get("template_version"):
                        application_id = None
                    elif observed := checked_postings.get(posting["canonical_key"]):
                        record_application_availability(writer, user, candidate, application_id, *observed)
            if application_id is None:
                _LOGGER.warning("Application package persistence rejected by a database guard")
            return application_id
        except SQLAlchemyError as error:
            sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
            _LOGGER.warning("Application package could not be persisted (SQLSTATE %s)", sqlstate or "unknown")
            return None

    deadline = monotonic() + 45
    ai_deadline = deadline + 30
    ai_attempts = 0

    def select_evidence(listing, relevance):
        nonlocal ai_attempts
        if not payload.external_processing_authorized or ai_attempts >= 3 or source_name(listing.source_key):
            return None
        ai_attempts += 1
        try:
            return choose_evidence(admission.bounded(ai_deadline),
                                   ExecutionScope(user, candidate, snapshot.master_id, "application_tailoring"),
                                   profile, listing, relevance, career_direction=payload.role)
        except SQLAlchemyError:
            _LOGGER.warning("Application tailoring admission database unavailable")
            return None
    rotation = datetime.now(UTC).date().toordinal()
    rotated = select_boards(BOARDS, rotation)
    if country_for(profile.location or payload.location) == "india":
        local_pool = select_boards(tuple(board for board in BOARDS if board.india_advertised), rotation)
        rotated = tuple(dict.fromkeys((*local_pool[:8], *rotated)))
    boards = rotated[:16]
    queries = plan_search(roles, current_location=profile.location, preferred=payload.location,
                          work_mode=payload.work_mode, early_career=not profile.experience,
                          employment=payload.employment_type, skills=sorted(named_skills(resume)),
                          relocation=payload.relocation)
    terms = plan_terms(roles)
    with httpx.Client(timeout=httpx.Timeout(6, connect=3), follow_redirects=False, trust_env=False) as client:
        connector = PublicBoards(client, deadline=deadline - 10)
        verifier = ApplicationVerifier(client, deadline=deadline)
        extra = HuntSources(client, deadline=deadline - 10)

        def check_posting(listing):
            check = verifier.check(listing)
            observed = check.listing or listing
            evidence = availability_evidence({}, check)
            if check.application_status == "open":
                checked_postings[posting_identity(observed)[0]] = (observed.model_dump(mode="json"), evidence)
            elif specific is not None and check.application_status in {"closed", "expired"}:
                with Session(bind) as writer, writer.begin():
                    record_application_availability(writer, user, candidate, payload.regenerate_application_id,
                                                    observed.model_dump(mode="json"), evidence)
            return check

        result = run_hunt(
            snapshot, resume, Context(snapshot.profile_version, roles),
            HuntPreferences(payload.location, payload.work_mode, payload.employment_type, payload.relocation),
            discover_jobs=lambda context: discover(lambda: context, boards, connector, result_limit=None,
                extra_sources=lambda: extra.search(queries, lambda title: bool(match_reason(title, "", terms)))),
            verify=check_posting,
            persist=persist,
            profile=profile, tailor=select_evidence, specific=specific,
        )
    discovery = result.get("discovery")
    metrics = discovery.metrics if discovery else None
    return HuntSummary(
        roles=[role.role_title for role in roles], sources_checked=metrics.sources_attempted if metrics else 1,
        sources_incomplete=metrics.sources_selected - metrics.sources_succeeded if metrics else int(not result["verified"]),
        discovered=len(discovery.jobs) if discovery else 1, checked=result["checked"], verified=result["verified"],
        known_disqualifications=result["known_disqualifications"],
        applications=result["available"], preparation_failures=result["failures"],
        preparation_failure_reasons=result["failure_reasons"],
        eligibility_review=result["eligibility_review"],
        sources_succeeded=metrics.sources_succeeded if metrics else result["verified"],
        duplicates=discovery.duplicate_count if discovery else 0, coverage=result["coverage"], shortlist=result["shortlist"],
    )


@router.get("/applications")
def list_applications(response: Response, identity: Identity, session: Database,
                      offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
                      collection: Literal["current", "history"] = "current") -> list[ApplicationCard]:
    response.headers["Cache-Control"] = "no-store"
    user, candidate = _owner(identity)
    rows = read_versions(session, user, candidate, offset=offset, collection=collection)
    keys = [posting_identity(_package_listing(row["package"]))[0] for row in rows]
    observed = memory(session, user, candidate, "postings", keys=list(set(keys))) if keys else {}
    return [_card(row, observed.get(key)) for row, key in zip(rows, keys, strict=True)]


@router.post("/applications/{application_id}/availability")
def recheck_application(application_id: UUID, response: Response, identity: Identity, session: Database) -> ApplicationCard:
    response.headers["Cache-Control"] = "no-store"
    user, candidate = _owner(identity)
    options = read_versions(session, user, candidate, application=application_id)
    if not options:
        options = [row for row in read_versions(session, user, candidate, application=application_id, collection="history")
                   if row["is_latest"]]
    if not options:
        raise HTTPException(404, detail={"code": "application_not_found"})
    row = options[0]
    listing = _package_listing(row["package"])
    key, original = posting_identity(listing)
    existing = memory(session, user, candidate, "postings", keys=[key]).get(key) or {
        "listing": listing.model_dump(mode="json"),
    }
    if "sources" in existing:
        _, original = posting_identity(Listing.model_validate(existing["listing"]))
    session.rollback()
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, detail={"code": "job_hunt_busy"})
    try:
        with httpx.Client(timeout=httpx.Timeout(6, connect=3), trust_env=False, follow_redirects=False) as client:
            check = ApplicationVerifier(client, deadline=monotonic()+12).check(original)
        if evidence := availability_evidence(existing, check):
            saved = record_application_availability(session, user, candidate, application_id,
                                                     listing.model_dump(mode="json"), evidence)
            session.commit()
            if saved is not None:
                existing["check"] = saved
        return _card(row, existing)
    finally:
        _SLOTS.release()


@router.post("/applications/approve")
def approve_applications(payload: ApprovalRequest, response: Response,
                         identity: Identity, session: Database) -> dict[str, int]:
    response.headers["Cache-Control"] = "no-store"
    try:
        count = approve_packages(session, *_owner(identity), [item.model_dump(mode="json") for item in payload.packages])
        session.commit()
    except StaleApplicationSelection:
        session.rollback()
        raise HTTPException(409, detail={"code": "application_selection_changed"}) from None
    return {"approved": count}


@router.get("/applications/{application_id}/files/{filename}", response_class=Response)
def download_file(application_id: UUID, filename: str, snapshot_id: UUID,
                  identity: Identity, session: Database) -> Response:
    if filename not in FILES:
        raise HTTPException(404, detail="Application file not found")
    rows = read_versions(session, *_owner(identity), application=application_id, snapshot=snapshot_id)
    if not rows:
        raise HTTPException(404, detail="Application file not found")
    media, key = FILES[filename]
    return Response(b64decode(rows[0]["package"]["files"][key], validate=True), media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })
