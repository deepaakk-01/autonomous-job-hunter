"""Evidence-bound LangGraph matching for a bounded batch of saved jobs."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import Context
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel

from app.agents.job_validation import MAX_VALIDATION_JOBS, SavedListing, ValidationStale, ValidationUnavailable
from app.agents.role_context import CandidateSnapshot
from app.services.job_matching import CandidateMatchContext, RequirementComparison, compare_requirement, preliminary_requirements
from app.services.job_requirement_analysis import GroundedGroup
from app.services.job_scoring import Eligibility, RoleAlignment, Suitability, logical_groups, score_requirements

AnalysisState = Literal["current", "stale", "missing"]


@dataclass(frozen=True)
class MatchListing:
    listing: SavedListing
    analysis_state: AnalysisState
    analysis_id: UUID | None = None
    groups: tuple[GroundedGroup, ...] = ()
    role_alignment: RoleAlignment | None = None
    preview_basis: PreliminaryBasis | None = None
    review_id: UUID | None = None
    review_version: int | None = None


@dataclass(frozen=True)
class MatchInputs:
    profile: CandidateSnapshot
    jobs: tuple[MatchListing, ...]
    basis: dict | None = None


class Coverage(BaseModel):
    satisfied: int
    unmet: int
    unknown: int


class PreliminaryBasis(BaseModel):
    listing_snapshot_id: UUID
    configuration_hash: str
    provenance: Literal["automatic_partial", "deterministic"]


class JobComparison(BaseModel):
    job_id: UUID
    title: str
    company_name: str
    location: str | None
    source_work_mode: str | None = None
    source_url: str
    availability: Literal["uncertain", "verified_open", "unavailable"]
    source_status: str
    analysis_state: AnalysisState
    comparison_state: Literal["current_analysis", "preliminary", "unavailable", "historical", "no_evidence"]
    mandatory_evidence: Literal["observed_gap", "needs_evidence", "all_observed_met", "not_assessed"]
    mandatory_coverage: Coverage
    preferred_coverage: Coverage
    ambiguous_count: int
    comparisons: list[RequirementComparison]
    preliminary_basis: PreliminaryBasis | None = None
    analysis_provenance: Literal["automatic", "human_reviewed"] | None = None
    review_id: UUID | None = None
    review_version: int | None = None
    evidence_snapshot_id: UUID | None = None
    evidence_fresh: bool | None = None
    eligibility_status: Eligibility | None = None
    suitability: Suitability | None = None
    score_blockers: list[str] = []
    match_id: UUID | None = None
    evaluated_at: datetime | None = None
    assessment_status: Literal["current", "historical"] | None = None
    cohort_rank: int | None = None
    deadline_at: datetime | None = None


class _State(TypedDict, total=False):
    inputs: MatchInputs
    context: CandidateMatchContext
    results: list[JobComparison]


def _coverage(comparisons: list[RequirementComparison], priority: str) -> Coverage:
    states = [item.satisfied for item in comparisons if item.requirement.priority == priority]
    return Coverage(satisfied=sum(value is True for value in states), unmet=sum(value is False for value in states),
                    unknown=sum(value is None for value in states))


def _compare(job: MatchListing, context: CandidateMatchContext) -> JobComparison:
    listing = job.listing
    availability = listing.listing_status
    groups = ()
    if not listing.is_current:
        state = "historical"
    elif availability == "unavailable" or listing.source_status in {"expired", "fake", "invalid"}:
        state = "unavailable"
    elif job.analysis_state == "current":
        state = "current_analysis"
        groups = job.groups
    elif listing.listing_snapshot_id is not None:
        groups = job.groups if job.preview_basis is not None else preliminary_requirements(listing.description)
        state = "preliminary" if groups else "no_evidence"
    else:
        state = "no_evidence"

    comparisons = logical_groups([compare_requirement(group, context) for group in groups])
    eligibility, suitability, blockers = None, None, ["current_completed_analysis_required"]
    if state == "current_analysis":
        role = job.role_alignment or RoleAlignment(job_title=listing.job_title)
        eligibility, suitability, blockers = score_requirements(comparisons, role, context.experience.as_of)
    mandatory = _coverage(comparisons, "mandatory")
    ambiguous = sum(item.requirement.priority == "ambiguous" for item in comparisons)
    if mandatory.unmet:
        evidence = "observed_gap"
    elif comparisons and (ambiguous or mandatory.unknown or state == "preliminary"):
        evidence = "needs_evidence"
    elif mandatory.satisfied:
        evidence = "all_observed_met"
    else:
        evidence = "not_assessed"
    return JobComparison(
        job_id=listing.job_id, title=listing.job_title, company_name=listing.company_name, location=listing.location_text,
        source_url=listing.source_url, source_work_mode=listing.source_work_mode,
        availability=availability, source_status=listing.source_status,
        analysis_state=job.analysis_state, comparison_state=state,
        mandatory_evidence=evidence, mandatory_coverage=mandatory, preferred_coverage=_coverage(comparisons, "preferred"),
        ambiguous_count=ambiguous, comparisons=comparisons, eligibility_status=eligibility,
        suitability=suitability, score_blockers=blockers,
        preliminary_basis=job.preview_basis if state in {"preliminary", "no_evidence"} else None,
        analysis_provenance=("human_reviewed" if job.review_id else "automatic") if state == "current_analysis" else None,
        review_id=job.review_id, review_version=job.review_version,
        evidence_snapshot_id=listing.listing_snapshot_id if state == "current_analysis" else None,
        evidence_fresh=True if state == "current_analysis" else None,
    )


def match_jobs(load: Callable[[], MatchInputs],
               persist: Callable[[MatchInputs, list[JobComparison]], list[JobComparison]] | None = None) -> list[JobComparison]:
    def prepare(_state: _State) -> _State:
        inputs = load()
        if not 1 <= len(inputs.jobs) <= MAX_VALIDATION_JOBS:
            raise ValidationUnavailable
        as_of = date.fromisoformat(inputs.basis["evaluation_period"]) if inputs.basis else datetime.now(UTC).date()
        return {"inputs": inputs, "context": CandidateMatchContext.from_facts(inputs.profile.facts, as_of=as_of)}

    def assess(state: _State) -> _State:
        return {"results": [_compare(job, state["context"]) for job in state["inputs"].jobs]}

    def recheck(state: _State) -> _State:
        try:
            latest = load()
        except ValidationUnavailable:
            raise ValidationStale from None
        if latest != state["inputs"]:
            raise ValidationStale
        return {}

    def save(state: _State) -> _State:
        return {"results": persist(state["inputs"], state["results"])}

    graph = StateGraph(_State)
    graph.add_node("load_confirmed_context", prepare)
    graph.add_node("compare_saved_jobs", assess)
    graph.add_node("verify_freshness", recheck)
    graph.add_edge(START, "load_confirmed_context")
    graph.add_edge("load_confirmed_context", "compare_saved_jobs")
    graph.add_edge("compare_saved_jobs", "verify_freshness")
    if persist is None:
        graph.add_edge("verify_freshness", END)
    else:
        graph.add_node("persist_and_rank", save)
        graph.add_edge("verify_freshness", "persist_and_rank")
        graph.add_edge("persist_and_rank", END)
    def invoke() -> list[JobComparison]:
        with tracing_context(enabled=False):
            return graph.compile().invoke({}, config={"callbacks": []})["results"]

    return Context().run(invoke)
