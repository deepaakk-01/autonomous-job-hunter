"""Evidence previews for a bounded set of candidate-owned postings."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel

from app.agents.role_context import CandidateSnapshot
from app.integrations.job_verification import Availability, SourceCheck
from app.services.job_requirement_analysis import ComparedGroup, ExtractionIssue
from app.services.job_requirement_preview import Assessment, Requirement, RiskWarning, assess, extract_requirements, risk_warnings

MAX_VALIDATION_JOBS = 4
ADVERSE = {"invalid", "fake"}


class SavedListing(BaseModel):
    job_id: UUID
    job_title: str
    company_name: str
    source_key: str
    source_url: str
    apply_url: str | None
    description: str
    location_text: str | None
    source_work_mode: str | None
    source_employment_type: str | None
    posted_at: datetime | None
    source_updated_at: datetime | None
    retrieved_at: datetime
    listing_status: Availability
    source_status: str
    is_current: bool
    posting_id: str | None = None
    listing_revision: str | None = None
    listing_id: UUID | None = None
    listing_snapshot_id: UUID | None = None
    discovery_context: dict | None = None


class Verifier(Protocol):
    def check(self, source_key: str, source_url: str, posting_id: str | None = None) -> SourceCheck: ...


@dataclass(frozen=True)
class Inputs:
    profile: CandidateSnapshot
    jobs: tuple[SavedListing, ...]


class VerificationEvidence(BaseModel):
    verification_id: UUID
    listing_snapshot_id: UUID
    checked_at: datetime
    outcome: Availability
    evidence: str
    warnings: list[RiskWarning]


class AnalysisResult(BaseModel):
    status: Literal["current", "generated", "reused", "stale", "missing", "deferred", "skipped", "blocked", "incomplete", "failed", "unavailable"]
    analyzed_at: datetime | None = None
    listing_snapshot_id: UUID | None = None
    configuration_hash: str | None = None
    provenance: Literal["automatic", "automatic_partial"] | None = None
    groups: list[ComparedGroup] = []
    blockers: list[str] = []
    issues: list[ExtractionIssue] = []
    diagnostics: list[str] = []
    provider_http_status: int | None = None
    retry_after_seconds: int | None = None


class ValidationResult(BaseModel):
    job_id: UUID
    title: str
    source_key: str
    source_availability: Availability
    saved_availability: Availability
    source_evidence: str
    checked_at: datetime
    used_live_content: bool
    content_changed: bool | None
    source_check_attempted: bool | None = None
    warnings: list[RiskWarning]
    requirements: list[Assessment]
    verification_history: list[VerificationEvidence] = []
    analysis: AnalysisResult | None = None


class ValidationUnavailable(Exception):
    pass


class ValidationStale(Exception):
    pass


class _State(TypedDict, total=False):
    inputs: Inputs
    checks: tuple[SourceCheck, ...]
    requirements: list[list[Requirement]]
    results: list[ValidationResult]


def _employer_key(label: str) -> str:
    return "".join(character for character in label.casefold() if character.isalnum())


def validate_jobs(
    load: Callable[[], Inputs], verifier: Verifier,
    record: Callable[[Inputs, tuple[SourceCheck, ...], list[ValidationResult]], None] | None = None,
    enrich: Callable[[Inputs, tuple[SourceCheck, ...], list[ValidationResult]], list[ValidationResult]] | None = None,
) -> list[ValidationResult]:
    inputs = load()
    if not 1 <= len(inputs.jobs) <= MAX_VALIDATION_JOBS:
        raise ValidationUnavailable

    def verify(state: _State) -> dict:
        checks = []
        for job in state["inputs"].jobs:
            if job.source_status in ADVERSE:
                checks.append(SourceCheck(
                    availability="uncertain",
                    evidence="The saved record has an adverse classification and was not rechecked.",
                    checked_at=datetime.now(UTC), identity_issue=True, attempted=False,
                ))
            else:
                checks.append(verifier.check(job.source_key, job.source_url, job.posting_id))
        return {"checks": tuple(checks)}

    def extract(state: _State) -> dict:
        requirements = []
        for job, check in zip(state["inputs"].jobs, state["checks"], strict=True):
            description = check.listing.description if check.listing else job.description
            requirements.append(
                extract_requirements(description) if check.availability != "unavailable" and not check.identity_issue else []
            )
        return {"requirements": requirements}

    def render(state: _State) -> dict:
        results = []
        requirements_by_job = state.get("requirements", [[] for _ in state["checks"]])
        for job, check, requirements in zip(state["inputs"].jobs, state["checks"], requirements_by_job, strict=True):
            live = check.listing
            fields = ("job_title", "description", "location_text", "source_work_mode", "source_employment_type",
                      "source_url", "apply_url", "posted_at", "source_updated_at")
            warnings = risk_warnings(live.description if live else job.description)
            if check.identity_issue:
                warnings.insert(0, RiskWarning(message="This source needs manual verification.", evidence=check.evidence))
            if check.destination_issue:
                warnings.append(RiskWarning(
                    message="The application destination needs manual verification.",
                    evidence="The provider supplied an application URL outside this board's verified URL rules.",
                ))
            if check.employer_label and _employer_key(check.employer_label) != _employer_key(job.company_name):
                warnings.append(RiskWarning(
                    message="The employer label differs from the saved board name. Verify the employer.",
                    evidence=f"Source: {check.employer_label}. Saved board: {job.company_name}.",
                ))
            results.append(ValidationResult(
                job_id=job.job_id, title=job.job_title, source_key=job.source_key, source_availability=check.availability,
                saved_availability=job.listing_status, source_evidence=check.evidence, checked_at=check.checked_at,
                source_check_attempted=check.attempted,
                used_live_content=live is not None, content_changed=(
                    any(getattr(live, field) != getattr(job, field) for field in fields) if live else None
                ), warnings=warnings, requirements=[assess(req, state["inputs"].profile.facts) for req in requirements],
            ))
        return {"results": results}

    def recheck(state: _State) -> dict:
        try:
            latest = load()
        except ValidationUnavailable:
            raise ValidationStale from None
        if (latest.profile.fingerprint != state["inputs"].profile.fingerprint
                or latest.jobs != state["inputs"].jobs):
            raise ValidationStale
        return {}

    def persist(state: _State) -> dict:
        recheck(state)
        record(state["inputs"], state["checks"], state["results"])
        try:
            updated = load()
        except ValidationUnavailable:
            raise ValidationStale from None
        original = state["inputs"]
        if (updated.profile.fingerprint != original.profile.fingerprint or any(
            after.discovery_context != before.discovery_context or after.listing_id != before.listing_id
            for before, after in zip(original.jobs, updated.jobs, strict=True)
        )):
            raise ValidationStale
        return {"inputs": updated}

    def analyze(state: _State) -> dict:
        return {"results": enrich(state["inputs"], state["checks"], state["results"])}

    graph = StateGraph(_State)
    graph.add_node("verify", verify)
    graph.add_node("extract", extract)
    graph.add_node("render", render)
    graph.add_node("recheck", recheck)
    graph.add_edge(START, "verify")
    graph.add_conditional_edges(
        "verify", lambda state: "extract" if any(
            check.availability != "unavailable" and not check.identity_issue for check in state["checks"]
        ) else "render", {"extract": "extract", "render": "render"},
    )
    graph.add_edge("extract", "render")
    previous = "render"
    if record is not None:
        graph.add_node("persist", persist)
        graph.add_edge(previous, "persist")
        previous = "persist"
    if enrich is not None:
        graph.add_node("analyze", analyze)
        graph.add_edge(previous, "analyze")
        previous = "analyze"
    graph.add_edge(previous, "recheck")
    graph.add_edge("recheck", END)
    with tracing_context(enabled=False):
        return graph.compile().invoke({"inputs": inputs})["results"]
