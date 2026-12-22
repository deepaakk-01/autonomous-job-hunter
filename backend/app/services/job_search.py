"""Wire the parent job-search graph to the approved database and agents."""

from contextlib import ExitStack, contextmanager
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agents.job_discovery import RolesRequired
from app.agents.job_search import (
    DISCOVERY_SECONDS, NEW_ANALYSIS_LIMIT, SAVED_SCAN_LIMIT, SEARCH_SECONDS, VALIDATION_SECONDS,
    Opportunity, OpportunityPool, SearchBusy, SearchContext, SearchLimits, SearchReadiness, SearchStageError,
    SearchSteps, VerifiedBatch, run_search,
)
from app.agents.job_validation import Inputs, ValidationStale, ValidationUnavailable, validate_jobs
from app.agents.role_context import PostgresRoleContext
from app.core.config import settings
from app.integrations.job_boards import PublicBoards
from app.integrations.job_verification import PublicPostingVerifier
from app.services.discovery_persistence import DiscoveryUnavailable, read_discovery, run_discovery
from app.services.external_execution import Blocker, ExecutionDenied, ExternalExecutionAdmission
from app.services.job_match_store import evaluate_saved_jobs
from app.services.job_requirement_analysis import configuration
from app.services.job_validation_store import JobValidationStore
from app.services.role_suggestions import PersistentRoleInference, current_roles

_KEY = "hashtextextended('ajh:job-search:' || CAST(:candidate AS text),0)"
_RECENT_PROFILES = 256
_RECENT_JOBS = 160


@dataclass
class _Rotation:
    offset: int = 0
    counter: int = 0
    visits: OrderedDict[UUID, tuple[UUID | None, int, str | None]] = field(default_factory=OrderedDict)
    last_discovery: datetime | None = None


_ROTATIONS: OrderedDict[tuple[UUID, str, str], _Rotation] = OrderedDict()
_ROTATION_LOCK = Lock()


def _rotation(candidate: UUID, fingerprint: str, configuration_hash: str) -> _Rotation:
    key = (candidate, fingerprint, configuration_hash)
    with _ROTATION_LOCK:
        value = _ROTATIONS.get(key)
        if value is None:
            value = _ROTATIONS[key] = _Rotation()
        _ROTATIONS.move_to_end(key)
        if len(_ROTATIONS) > _RECENT_PROFILES:
            _ROTATIONS.popitem(last=False)
        return value


def _datetime(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value) if isinstance(value, str) else None


@contextmanager
def _search_lock(engine: Engine, candidate: UUID):
    # One parent per candidate across processes. This connection is idle and
    # has no transaction during public HTTP or model calls.
    with engine.connect() as connection:
        params = {"candidate": candidate}
        acquired = connection.scalar(text(f"SELECT pg_try_advisory_lock({_KEY})"), params)
        try:
            connection.commit()
            if not acquired:
                raise SearchBusy
            yield
        finally:
            if acquired:
                try:
                    connection.rollback()
                    released = connection.scalar(text(f"SELECT pg_advisory_unlock({_KEY})"), params)
                    connection.commit()
                    if not released:
                        connection.invalidate()
                except Exception:
                    connection.invalidate()
                    raise


class JobSearch:
    def __init__(self, engine: Engine, user: UUID, candidate: UUID, admission: ExternalExecutionAdmission,
                 source_slot: BoundedSemaphore) -> None:
        self.engine = engine
        self.user = user
        self.candidate = candidate
        self.admission = admission
        self.source_slot = source_slot
        self.validation = JobValidationStore(engine, user, candidate)

    def _context(self, session: Session) -> SearchContext:
        return SearchContext(PostgresRoleContext.read(session, self.candidate),
                             current_roles(session, user_id=self.user, candidate_id=self.candidate))

    @contextmanager
    def _reader(self):
        with Session(self.engine) as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            yield session

    def context(self) -> SearchContext:
        with self._reader() as session:
            return self._context(session)

    def readiness(self, context: SearchContext) -> SearchReadiness:
        return SearchReadiness(profile_ready=context.ready,
                               confirmed_facts=len(context.profile.facts) if context.profile else 0,
                               current_roles=len(context.roles),
                               external_processing_enabled=settings.llm_external_processing_enabled,
                               limits=SearchLimits(attempts_per_operation=self.admission.limits().attempts))

    @contextmanager
    def _public_http(self):
        if not self.source_slot.acquire(blocking=False):
            raise SearchBusy
        try:
            with httpx.Client(timeout=httpx.Timeout(4, connect=3), follow_redirects=False, trust_env=False) as client:
                yield client
        finally:
            self.source_slot.release()

    def _saved(self, expected: SearchContext, rotation: _Rotation, *, refreshed: bool) -> OpportunityPool:
        config, digest = configuration(settings)
        key = {"configuration": config, "configuration_hash": digest}
        offset = 0 if refreshed else rotation.offset
        page = read_discovery(self.engine, self.user, self.candidate, "current", offset=offset, limit=SAVED_SCAN_LIMIT)
        if offset and not page["jobs"]:
            offset = 0
            page = read_discovery(self.engine, self.user, self.candidate, "current", limit=SAVED_SCAN_LIMIT)
        if not refreshed:
            rotation.offset = offset + SAVED_SCAN_LIMIT if offset + SAVED_SCAN_LIMIT < page["total"] else 0
        history = read_discovery(self.engine, self.user, self.candidate, "history", limit=1)["runs"]
        recent = _datetime(history[0]["started_at"]) if history and history[0]["is_current"] else None
        recent = max((stamp for stamp in (recent, rotation.last_discovery) if stamp is not None), default=None)
        with self._reader() as session:
            if self._context(session) != expected:
                raise ValidationStale
            rows = []
            for job in page["jobs"]:
                listing = self.validation.context(session, UUID(str(job["job_id"])))
                if listing is None:
                    continue
                saved = self.validation.read_saved(session, listing, key)
                analysis = saved["analysis"]
                checked = next((_datetime(item["checked_at"]) for item in saved["history"]
                                if item["listing_snapshot_id"] == str(listing.listing_snapshot_id)
                                and item["outcome"] == "verified_open"), None)
                snapshot, seen, previous = rotation.visits.get(listing.job_id, (None, 0, None))
                if snapshot != listing.listing_snapshot_id:
                    seen, previous = 0, None
                rows.append(Opportunity(listing, bool(analysis and analysis["analysis_status"] == "completed"
                                                      and analysis["listing_snapshot_id"] == str(listing.listing_snapshot_id)),
                                        last_checked=checked, last_seen=seen, prior_analysis=previous))
        return OpportunityPool(tuple(rows), page["total"], offset, recent)

    def _discover(self, deadline: float) -> dict:
        with self._public_http() as client:
            try:
                return run_discovery(self.engine, self.user, self.candidate,
                                     PublicBoards(client, deadline=min(deadline, monotonic() + DISCOVERY_SECONDS)))
            except DiscoveryUnavailable as error:
                if error.code == "job_discovery_busy":
                    raise SearchBusy from None
                if error.code in {"current_roles_required", "role_context_changed"}:
                    raise ValidationStale from None
                raise SearchStageError(error.code) from None
            except RolesRequired:
                raise ValidationStale from None

    def _verify(self, expected: SearchContext, selection: tuple[Opportunity, ...], *,
                deadline: float, admission: ExternalExecutionAdmission, authorized: bool) -> VerifiedBatch:
        ids = [item.listing.job_id for item in selection]
        matchable = {}
        slots_used = 0

        def fresh():
            with self._reader() as session:
                if self._context(session) != expected:
                    raise ValidationStale
                jobs = tuple(self.validation.context(session, job) for job in ids)
                if any(job is None for job in jobs):
                    raise ValidationUnavailable
                return Inputs(expected.profile, jobs)

        initial = fresh()
        if initial.jobs != tuple(item.listing for item in selection):
            raise ValidationStale
        initial_read = iter((initial,))

        def load():
            return next(initial_read, None) or fresh()

        def before_analysis(result):
            nonlocal slots_used
            if result.warnings:
                return "listing_manual_review_required"
            if result.source_availability != "verified_open":
                return "source_validation_required"
            if not authorized:
                return str(Blocker.UNAUTHORIZED)
            if slots_used >= NEW_ANALYSIS_LIMIT:
                return "search_analysis_limit"
            try:
                admission.check_time()
            except ExecutionDenied:
                return str(Blocker.TIME_LIMIT)
            admission.check_analysis_cooldown()
            slots_used += 1
            return None

        def enrich(inputs, checks, results):
            source.close()
            for job, check, result in zip(inputs.jobs, checks, results, strict=True):
                if (not check.identity_issue and check.availability != "unavailable" and not result.warnings
                        and job.listing_status != "unavailable" and job.source_status not in {"invalid", "fake", "expired"}):
                    matchable[job.job_id] = job
            return self.validation.enrich(inputs, checks, results, admission=admission, authorized=authorized,
                                          before_analysis=before_analysis)

        with ExitStack() as source:
            client = source.enter_context(self._public_http())
            result = validate_jobs(load, PublicPostingVerifier(client, deadline=min(deadline, monotonic() + VALIDATION_SECONDS)),
                                   self.validation.record, enrich)
        return VerifiedBatch(result, matchable, slots_used)

    def run(self, *, authorized: bool):
        with _search_lock(self.engine, self.candidate):
            deadline = monotonic() + SEARCH_SECONDS
            admission = self.admission.bounded(deadline)

            def current_rotation(context: SearchContext) -> _Rotation:
                return _rotation(self.candidate, context.profile.fingerprint, configuration(settings)[1])

            def saved(context, refreshed):
                rotation = current_rotation(context)
                if refreshed:
                    rotation.last_discovery = datetime.now(UTC)
                return self._saved(context, rotation, refreshed=refreshed)

            def verify(context, selection):
                verified = self._verify(context, selection, deadline=deadline, admission=admission, authorized=authorized)
                rotation = current_rotation(context)
                rotation.counter += 1
                by_id = {item.listing.job_id: item.listing for item in selection}
                for report in verified.reports:
                    job = verified.matchable.get(report.job_id, by_id[report.job_id])
                    prior = rotation.visits.get(job.job_id)
                    status = report.analysis.status if report.analysis else None
                    if status not in {"failed", "incomplete", "generated", "current", "reused"}:
                        status = prior[2] if prior and prior[0] == job.listing_snapshot_id else None
                    rotation.visits[job.job_id] = (job.listing_snapshot_id, rotation.counter, status)
                    rotation.visits.move_to_end(job.job_id)
                    if len(rotation.visits) > _RECENT_JOBS:
                        rotation.visits.popitem(last=False)
                return verified

            def match(context, verified):
                return evaluate_saved_jobs(
                    self.engine, self.user, self.candidate, list(verified.matchable),
                    expected_profile=context.profile.fingerprint, expected_roles=context.roles,
                    expected_listings=verified.matchable,
                ) if verified.matchable else []

            steps = SearchSteps(
                context=self.context, readiness=self.readiness, saved=saved, discover=lambda: self._discover(deadline),
                infer_roles=lambda: PersistentRoleInference(self.engine, admission=admission).run(
                    user_id=self.user, candidate_id=self.candidate, authorize_external_processing=authorized),
                validate=verify,
                match=match,
            )
            return run_search(steps, authorized=authorized, deadline=deadline)
