"""Request-scoped parent graph for a bounded, candidate-owned job search."""

from collections.abc import Callable
from contextvars import Context
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import re
from time import monotonic
from typing import Literal, NotRequired, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.agents.discovery_terms import match_reason
from app.agents.job_discovery import MAX_BOARDS, DiscoveryMetrics, RolesRequired, plan_terms
from app.agents.job_matching import JobComparison
from app.agents.job_validation import MAX_VALIDATION_JOBS, SavedListing, ValidationResult, ValidationStale, ValidationUnavailable
from app.agents.role_context import CandidateSnapshot
from app.agents.role_inference import Outcome
from app.services.external_execution import Blocker, ExecutionDenied
from app.services.job_matching import CandidateMatchContext, compare_requirement, preliminary_requirements
from app.services.job_requirement_preview import risk_warnings
from app.services.job_scoring import normalized
from app.services.role_suggestions import RoleBatch, StoredRole

SEARCH_SECONDS = 120
DISCOVERY_SECONDS = 45
VALIDATION_SECONDS = 20
SAVED_SCAN_LIMIT = 40
NEW_ANALYSIS_LIMIT = 2
_EXCLUDED = {"invalid", "expired", "fake"}
_SENIOR = re.compile(r"\b(?:senior|sr|staff|principal|lead|director|head of|manager)\b", re.I)
_ENTRY = re.compile(r"\b(?:intern(?:ship)?|junior|jr|graduate|entry[- ]level|early career)\b", re.I)
_GEO = re.compile(r"\b(?:must be based|must (?:reside|live)|location restriction|"
                  r"(?:remote|hybrid|on[- ]site) only (?:in|within)|"
                  r"(?:remote|hybrid) (?:within|in)|only (?:applicants|candidates|residents)|"
                  r"(?:china|india|usa|uk|canada)[ -]based|relocation required)\b", re.I)
FRESHNESS = timedelta(days=7)
DISCOVERY_COOLDOWN = timedelta(minutes=15)


@dataclass(frozen=True)
class SearchContext:
    profile: CandidateSnapshot | None
    roles: tuple[StoredRole, ...]

    @property
    def ready(self) -> bool:
        return self.profile is not None and any(
            fact.category not in {"professional_link", "language"} for fact in self.profile.facts
        )


@dataclass(frozen=True)
class Opportunity:
    listing: SavedListing
    analysis_ready: bool
    last_checked: datetime | None = None
    last_seen: int = 0
    prior_analysis: str | None = None
    signals: tuple[str, ...] = ()
    role_id: UUID | None = None


@dataclass(frozen=True)
class OpportunityPool:
    rows: tuple[Opportunity, ...]
    saved_total: int
    offset: int = 0
    last_discovery: datetime | None = None


@dataclass(frozen=True)
class VerifiedBatch:
    reports: list[ValidationResult]
    matchable: dict[UUID, SavedListing]
    analysis_slots_used: int


class SearchBusy(Exception):
    pass


class SearchStageError(Exception):
    pass


class Stage(BaseModel):
    name: str
    status: Literal["completed", "partial", "blocked", "failed", "interrupted", "skipped"]
    codes: tuple[str, ...] = ()


class SearchLimits(BaseModel):
    dispatch_seconds: int = SEARCH_SECONDS
    discovery_seconds: int = DISCOVERY_SECONDS
    validation_seconds: int = VALIDATION_SECONDS
    saved_scan: int = SAVED_SCAN_LIMIT
    max_listings: int = MAX_VALIDATION_JOBS
    max_sources: int = MAX_BOARDS
    max_new_role_operations: int = 1
    max_new_analysis_operations: int = NEW_ANALYSIS_LIMIT
    attempts_per_operation: int


class SearchReadiness(BaseModel):
    profile_ready: bool
    confirmed_facts: int
    current_roles: int
    external_processing_enabled: bool
    limits: SearchLimits


class SourceSummary(BaseModel):
    source_name: str
    status: str
    error_code: str | None
    result_count: int


class SearchResult(BaseModel):
    outcome: Literal["completed", "partial", "blocked", "failed", "interrupted"]
    stages: list[Stage]
    readiness: SearchReadiness
    source_coverage: DiscoveryMetrics | None = None
    sources: list[SourceSummary] = []
    discovered: int = 0
    saved_considered: int = 0
    saved_total: int = 0
    selection_reasons: dict[UUID, tuple[str, ...]] = {}
    selected: int = 0
    source_checks: int = 0
    verified_open: int = 0
    completed_analyses: int = 0
    reused_analyses: int = 0
    incomplete_analyses: int = 0
    failed_analyses: int = 0
    analysis_slots_used: int = 0
    scored: int = 0
    unscored: int = 0
    validations: list[ValidationResult] = []
    ranked_opportunities: list[JobComparison] = []
    unscored_opportunities: list[JobComparison] = []
    ineligible_assessments: list[JobComparison] = []


@dataclass(frozen=True)
class SearchSteps:
    context: Callable[[], SearchContext]
    readiness: Callable[[SearchContext], SearchReadiness]
    infer_roles: Callable[[], RoleBatch]
    saved: Callable[[SearchContext, bool], OpportunityPool]
    discover: Callable[[], dict]
    validate: Callable[[SearchContext, tuple[Opportunity, ...]], VerifiedBatch]
    match: Callable[[SearchContext, VerifiedBatch], list[JobComparison]]


class _State(TypedDict):
    stages: list[Stage]
    context: NotRequired[SearchContext]
    pool: NotRequired[OpportunityPool]
    selection: NotRequired[tuple[Opportunity, ...]]
    discovery: NotRequired[dict]
    validation: NotRequired[VerifiedBatch]
    matches: NotRequired[list[JobComparison]]
    reviewed: NotRequired[frozenset[UUID]]
    stop: NotRequired[bool]


def _fresh(item: Opportunity, *, now: datetime) -> bool:
    return max(item.listing.retrieved_at, item.last_checked or item.listing.retrieved_at) >= now - FRESHNESS


def select_opportunities(pool: OpportunityPool, context: SearchContext, *, limit: int = MAX_VALIDATION_JOBS,
                         now: datetime | None = None) -> tuple[Opportunity, ...]:
    if context.profile is None or not context.roles or limit <= 0:
        return ()
    moment = now or datetime.now(UTC)
    evidence = CandidateMatchContext.from_facts(context.profile.facts, as_of=moment.date())
    roles = [(role, plan_terms((role,))) for role in context.roles]
    periods = {period.fact_id: period.kind for period in evidence.experience.periods}
    fact_titles = [(fact, value.get("summary", "")) for fact, value in evidence.facts
                   if fact.category in {"employment_experience", "project"} and isinstance(value, dict)]
    buckets = {role.role_id: [] for role, _ in roles}
    for item in pool.rows:
        job = item.listing
        if (not job.is_current or job.listing_status == "unavailable" or job.source_status in _EXCLUDED
                or risk_warnings(job.description)):
            continue
        title = normalized(job.job_title)
        relevance = []
        for role, phrases in roles:
            exact = title == normalized(role.role_title)
            title_fit = exact or match_reason(job.job_title, "", phrases) is not None
            if title_fit or match_reason(job.job_title, job.description, phrases):
                related = [(fact, name) for fact, name in fact_titles if isinstance(name, str)
                           and (normalized(name) == normalized(role.role_title) or match_reason(name, "", phrases))]
                professional = [name for fact, name in related if periods.get(str(fact.fact_id)) in {"employment", "freelance"}]
                practical = any(fact.category == "project" or periods.get(str(fact.fact_id)) == "internship"
                                for fact, _ in related)
                relevance.append((0 if exact else 1 if title_fit else 2, bool(professional), practical, role, professional))
        if not relevance:
            continue
        grade, professional, practical, role, employment_titles = min(
            relevance, key=lambda pair: (pair[0], not pair[1], not pair[2], pair[3].role_id)
        )
        groups = preliminary_requirements(job.description)
        durations = [compare_requirement(group, evidence).satisfied for group in groups
                     if group.kind == "professional_experience" and group.priority == "mandatory"]
        known_gap, duration_supported = False in durations, True in durations
        senior = bool(_SENIOR.search(job.job_title))
        entry = bool(_ENTRY.search(job.job_title))
        senior_supported = senior and (any(_SENIOR.search(name) for name in employment_titles)
                                      or (professional and duration_supported))
        senior_unknown = senior and not senior_supported
        geography = (any(group.kind == "geography" for group in groups) or bool(_GEO.search(job.description))
                     or bool(job.location_text and re.search(r"\b(?:only|must|restricted)\b", job.location_text, re.I)))
        prior = item.prior_analysis if item.prior_analysis in {"failed", "incomplete"} else None
        signals = ["exact_role_title" if grade == 0 else "related_role_title" if grade == 1 else "related_role_context"]
        if professional:
            signals.append("related_professional_evidence")
        if practical:
            signals.append("related_internship_or_project")
        if senior_unknown:
            signals.append("seniority_unverified")
        elif senior_supported:
            signals.append("seniority_supported")
        elif entry:
            signals.append("entry_level_listing")
        if known_gap:
            signals.append("explicit_duration_gap")
        elif duration_supported:
            signals.append("explicit_duration_supported")
        if geography:
            signals.append("advertised_location_restriction")
        if job.source_work_mode:
            signals.append("advertised_work_arrangement")
        if item.analysis_ready:
            signals.append("compatible_analysis")
        elif prior:
            signals.append(f"prior_analysis_{prior}")
        elif not item.last_seen:
            signals.append("not_reviewed_this_session")
        if job.listing_status == "verified_open":
            signals.append("previously_verified_open")
        item = replace(item, signals=tuple(signals), role_id=role.role_id)
        # Verified open, seniority and duration evidence are independent of the
        # relevance grade. Review age then rotates comparable candidates.
        priority = (known_gap, bool(prior), bool(item.last_seen), senior_unknown, not _fresh(item, now=moment),
                    job.listing_status != "verified_open", geography,
                    not (professional or (entry and practical)), not duration_supported, grade,
                    item.last_seen, not job.source_work_mode, -job.retrieved_at.timestamp(), job.job_id)
        buckets[role.role_id].append((priority, item))

    ranked = sorted((entry for group in buckets.values() for entry in group), key=lambda pair: pair[0])
    if not ranked:
        return ()
    # Keep one analysis-ready opportunity available for reuse. Other slots
    # prefer opportunities without a recent failed/incomplete analysis.
    reusable = next((item for _, item in ranked if item.analysis_ready), None)
    selected = [reusable] if reusable else []
    if len(selected) >= limit:
        return tuple(selected)
    for group in buckets.values():
        group.sort(key=lambda pair: pair[0])
        if reusable:
            group[:] = [pair for pair in group if pair[1].listing.job_id != reusable.listing.job_id]
    active = sorted((group for group in buckets.values() if group),
                    key=lambda group: (bool(reusable and group[0][1].role_id == reusable.role_id), group[0][0]))
    for depth in range(limit):
        for group in active:
            if depth < len(group):
                selected.append(group[depth][1])
                if len(selected) == limit:
                    return tuple(selected)
    return tuple(selected)


def discovery_decision(pool: OpportunityPool, selection: tuple[Opportunity, ...], *, roles: int,
                       now: datetime | None = None) -> tuple[bool, str]:
    moment = now or datetime.now(UTC)
    fresh = [item for item in selection if _fresh(item, now=moment)]
    unprocessed = [item for item in fresh if not item.analysis_ready and item.prior_analysis not in {"failed", "incomplete"}]
    if len(selection) < MAX_VALIDATION_JOBS:
        reason = "refresh_insufficient_viable_jobs"
    elif len(fresh) < 2:
        reason = "refresh_stale_pool"
    elif not unprocessed:
        if pool.offset + SAVED_SCAN_LIMIT < pool.saved_total:
            return False, "rotate_saved_pool"
        reason = "refresh_no_unprocessed_jobs"
    elif roles > 1 and len({item.role_id for item in fresh}) == 1 and len(unprocessed) < MAX_VALIDATION_JOBS:
        reason = "refresh_low_role_diversity"
    else:
        return False, "fresh_unprocessed_jobs"
    if pool.last_discovery is not None and moment - pool.last_discovery < DISCOVERY_COOLDOWN:
        return False, "discovery_recently_attempted"
    return True, reason


def run_search(steps: SearchSteps, *, authorized: bool, deadline: float) -> SearchResult:
    def mark(state: _State, name: str, status: str, *codes: str, **updates) -> dict:
        return {"stages": [*state["stages"], Stage(name=name, status=status, codes=codes)], **updates}

    def prepare(state: _State) -> dict:
        context = steps.context()
        if not context.ready:
            code = "current_master_required" if context.profile is None else "insufficient_confirmed_facts"
            return mark(state, "profile", "blocked", code, context=context, stop=True)
        return mark(state, "profile", "completed", context=context)

    def roles(state: _State) -> dict:
        original = state["context"]
        if original.roles:
            return mark(state, "career_roles", "completed", "roles_reused")
        if not authorized:
            return mark(state, "career_roles", "blocked", str(Blocker.UNAUTHORIZED), stop=True)
        try:
            result = steps.infer_roles()
            fresh = steps.context()
        except ExecutionDenied as error:
            return mark(state, "career_roles", "blocked", *map(str, error.blockers), stop=True)
        except SQLAlchemyError:
            return mark(state, "career_roles", "failed", "role_storage_unavailable", stop=True)
        if original.profile != fresh.profile or result.outcome == "stale_context":
            return mark(state, "career_roles", "interrupted", "search_inputs_changed", stop=True)
        if not fresh.roles:
            failure = result.outcome in {Outcome.PROVIDER_AUTH, Outcome.PROVIDER_UNAVAILABLE, Outcome.PROVIDER_FAILURE,
                                         Outcome.INVALID_OUTPUT, Outcome.CONTEXT_UNAVAILABLE}
            return mark(state, "career_roles", "failed" if failure else "blocked", result.outcome, stop=True)
        return mark(state, "career_roles", "completed", "roles_inferred" if result.outcome == "completed" else "roles_reused",
                    context=fresh)

    def saved(state: _State) -> dict:
        pool = steps.saved(state["context"], False)
        return mark(state, "saved_opportunities", "completed", pool=pool,
                    reviewed=frozenset(item.listing.job_id for item in pool.rows),
                    selection=select_opportunities(pool, state["context"]))

    def discover(state: _State) -> dict:
        refresh, reason = discovery_decision(state["pool"], state["selection"], roles=len(state["context"].roles))
        if not refresh:
            return mark(state, "discovery", "skipped", reason)
        if monotonic() >= deadline:
            return mark(state, "discovery", "partial", "search_time_limit")
        try:
            report = steps.discover()
        except (SearchBusy, SearchStageError) as error:
            return mark(state, "discovery", "partial" if state["selection"] else "blocked", reason,
                        "public_source_busy" if isinstance(error, SearchBusy) else str(error), stop=not state["selection"])
        if report["status"] == "interrupted":
            return mark(state, "discovery", "interrupted", "search_inputs_changed", discovery=report, stop=True)
        try:
            pool = steps.saved(state["context"], True)
        except (ValidationStale, ValidationUnavailable):
            return mark(state, "discovery", "interrupted", "search_inputs_changed", discovery=report, stop=True)
        selected = select_opportunities(pool, state["context"])
        outcome = report["status"]
        if outcome in {"partial", "failed"} and selected:
            outcome = "partial"
        return mark(state, "discovery", outcome, reason, *([report["error_code"]] if report.get("error_code") else []),
                    pool=pool, selection=selected, discovery=report,
                    reviewed=state["reviewed"].union(item.listing.job_id for item in pool.rows))

    def verify(state: _State) -> dict:
        if not state["selection"]:
            return mark(state, "opportunity_selection", "completed", "no_suitable_saved_opportunities", stop=True)
        if monotonic() >= deadline:
            return mark(state, "listing_validation", "partial", "search_time_limit", stop=True)
        result = steps.validate(state["context"], state["selection"])
        checks = sum(row.source_check_attempted is True for row in result.reports)
        progress = "completed" if checks == len(result.reports) else "partial"
        update = mark(state, "listing_validation", progress, validation=result)
        analyses = [row.analysis for row in result.reports if row.analysis is not None]
        issues = sorted({str(code) for analysis in analyses for code in (*analysis.blockers, *analysis.issues, *analysis.diagnostics)})
        incomplete = any(analysis.status not in {"generated", "current", "reused", "unavailable"} for analysis in analyses)
        return mark({"stages": update["stages"]}, "requirements_analysis", "partial" if incomplete else "completed",
                    *issues, validation=result)

    def match(state: _State) -> dict:
        result = steps.match(state["context"], state["validation"])
        return mark(state, "matching", "partial" if any(row.suitability is None for row in result) else "completed",
                    matches=result)

    def recover(node, name):
        def run(state: _State):
            try:
                return node(state)
            except (ValidationStale, ValidationUnavailable, RolesRequired):
                return mark(state, name, "interrupted", "search_inputs_changed", stop=True)
            except SearchBusy:
                return mark(state, name, "partial" if state.get("discovery") or state.get("pool") else "blocked",
                            "public_source_busy", stop=True)
            except SQLAlchemyError:
                return mark(state, name, "failed", "search_storage_unavailable", stop=True)
        return run

    graph = StateGraph(_State)
    nodes = [("profile", prepare), ("career_roles", roles), ("saved_opportunities", saved),
             ("discovery", discover), ("listing_validation", verify), ("matching", match)]
    for name, node in nodes:
        graph.add_node(name, recover(node, name))
    graph.add_edge(START, "profile")
    for (name, _), (following, _) in zip(nodes, nodes[1:]):
        graph.add_conditional_edges(name, lambda state: "stop" if state.get("stop") else "continue",
                                    {"stop": END, "continue": following})
    graph.add_edge("matching", END)

    def invoke():
        with tracing_context(enabled=False):
            return graph.compile().invoke({"stages": []}, config={"callbacks": []})

    state = Context().run(invoke)
    context = state.get("context", SearchContext(None, ()))
    discovery = state.get("discovery", {})
    verification = state.get("validation")
    reports = verification.reports if verification else []
    statuses = [row.analysis.status for row in reports if row.analysis is not None]
    matched = state.get("matches", [])
    scored = [row for row in matched if row.suitability is not None]
    scored.sort(key=lambda row: (row.eligibility_status == "ineligible", row.availability != "verified_open",
                                 ("100", "90_to_100", "80_to_90").index(row.suitability.coverage_band),
                                 row.eligibility_status or "", row.cohort_rank or 0, row.job_id))
    preview = [row for row in matched if row.suitability is None]
    stages = state["stages"]
    stage_statuses = {stage.status for stage in stages}
    outcome = "completed"
    if "interrupted" in stage_statuses:
        outcome = "interrupted"
    elif "failed" in stage_statuses:
        outcome = "partial" if discovery.get("total") or reports else "failed"
    elif "blocked" in stage_statuses:
        outcome = "blocked"
    elif "partial" in stage_statuses:
        outcome = "partial"
    return SearchResult(
        outcome=outcome, stages=stages, readiness=steps.readiness(context), source_coverage=discovery.get("metrics"),
        sources=discovery.get("sources", []),
        discovered=discovery.get("total", 0), saved_considered=len(state.get("reviewed", ())),
        saved_total=state["pool"].saved_total if "pool" in state else 0,
        selection_reasons={item.listing.job_id: item.signals for item in state.get("selection", ())},
        selected=len(state.get("selection", ())), source_checks=sum(row.source_check_attempted is True for row in reports),
        verified_open=sum(row.source_availability == "verified_open" for row in reports),
        completed_analyses=sum(status in {"current", "reused", "generated"} for status in statuses),
        reused_analyses=statuses.count("reused"), incomplete_analyses=statuses.count("incomplete"),
        failed_analyses=statuses.count("failed"), analysis_slots_used=verification.analysis_slots_used if verification else 0,
        scored=len(scored), unscored=len(preview), validations=reports,
        ranked_opportunities=[row for row in scored if row.eligibility_status != "ineligible"],
        ineligible_assessments=[row for row in scored if row.eligibility_status == "ineligible"], unscored_opportunities=preview,
    )
