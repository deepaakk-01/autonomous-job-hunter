"""Run and reuse candidate-scoped public searches across local and remote tracks."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
import re
from time import monotonic
from uuid import UUID, uuid4

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.discovery_terms import compact_internship_titles, match_reason, search_variants
from app.agents.job_discovery import Context, discover, plan_terms, select_boards
from app.agents.role_context import EligibleFact
from app.core.config import settings
from app.integrations.hunt_search_providers import INDEED, JSEARCH, TAVILY, SearchBatch, SearchProviders
from app.integrations.hunt_sources import HuntSources, source_name
from app.integrations.application_availability import ApplicationVerifier
from app.integrations.job_boards import BOARDS, Listing, PublicBoards
from app.integrations.job_verification import discovered_ats_posting
from app.integrations.workday_verification import workday_posting
from app.services.candidate_resume import CandidateResume
from app.services.external_execution import ExecutionScope, ExternalExecutionAdmission
from app.services.hunt_eligibility import assess_location, work_mode_for
from app.services.hunt_freshness import freshness
from app.services.hunt_employer_verification import (
    LOOKUP_OUTCOMES, employer_lookup_tasks, exact_employer_opening, reserve_employer_slots,
)
from app.services.application_tailoring import candidate_concepts, concepts
from app.services.hunt_locations import COUNTRY_CODES, Region, expand_location
from app.services.hunt_memory import (
    application_status, availability_evidence, choose_tasks, collect_observations, is_fresh, local_search_hubs, memory,
    posting_identity, remembered_identities, scope_key, selection, update_coverage,
)
from app.services.hunt_query_builder import PLANNER_FORMAT, QueryPlan, build_query_plan, early_career_evidence, focused_role_matches, search_label
from app.services.hunt_search_plan import SearchQuery
from app.services.job_matching import CandidateMatchContext, discovery_experience
from app.services.postgres_execution import settings_operation


class SearchScopeChanged(RuntimeError):
    pass


def provider_waves(tasks, *, jsearch_limit, tavily_limit, indeed_limit=0, local_hubs=()):
    """Keep a recent query in each track and reserve its final request for backfill."""
    first, reserve = [], []
    for provider, limit in ((JSEARCH, jsearch_limit), (INDEED, indeed_limit), (TAVILY, tavily_limit)):
        group = [task for task in tasks if task.provider == provider][:limit]
        for track in ("local", "remote"):
            scoped = [task for task in group if task.track == track]
            if len(scoped) >= 2:
                first.extend(scoped[:-1])
                reserve.append(scoped[-1])
            else:
                first.extend(scoped)
    # A first-pass city must not appear only in a reserve that may never run.
    for hub in local_hubs:
        if any(task.track == "local" and task.place == hub for task in first):
            continue
        if task := next((item for item in reserve if item.track == "local" and item.place == hub), None):
            reserve.remove(task)
            first.append(task)
    return first, reserve


def backfill_tasks(reserve, checks, *, active_count, batches, history=(), expand=False, local_open_count=None):
    if (active_count >= 50 and (local_open_count is None or local_open_count >= 5)) or (not expand and not any(
        item["application_status"] in {"closed", "expired"} for item in checks.values()
    )):
        return []
    blocked = {batch.report.source_key for batch in batches if batch.report.error in {
        "subscription_inactive", "credentials_rejected", "quota_exhausted", "rate_limited",
    }}
    replacements = []
    for task in reserve:
        if task.provider in blocked or (active_count >= 50 and task.track != "local"):
            continue
        interrupted = next((batch for batch in batches if batch.report.source_key == task.provider
                            and batch.task and batch.task.track == task.track
                            and batch.report.error in {"timeout", "run_limit"}), None)
        if interrupted:
            # A connection timeout did not establish a connection. Use only the
            # existing reserve, and never repeat a request with unknown billing.
            if task.provider == INDEED and (getattr(interrupted, "diagnostic", None) or {}).get(
                "timeout_phase"
            ) == "ConnectTimeout":
                replacements.append(interrupted.task)
            continue
        followups = [replace(batch.task, cursor=batch.cursor) for batch in batches
                     if task.provider in {JSEARCH, INDEED} and getattr(batch, "task", None) and getattr(batch, "cursor", None)
                     and batch.task.provider == task.provider and batch.task.track == task.track
                     and batch.task.cursor != batch.cursor]
        choices = [replace(task, window="month", cursor=""), *followups] if expand else [*followups, task]
        if expand:
            choices.append(task)
        if choice := next((candidate for candidate in choices if candidate.key not in history), None):
            replacements.append(choice)
    return replacements


def verify_observations(verifier, rows, local, remote, residence, *, early, limit, audit, already_checked=(),
                        experience_context=None, candidate_skills=frozenset(), documented_projects=(),
                        actual_residence=""):
    """Try strong, directly checkable vacancies across both geographic tracks."""
    now = datetime.now(UTC)
    checked = {}
    examined = 0
    track_rows = {"local": [], "remote": []}
    blocked = {"closed", "expired"}
    for key, row in rows.items():
        job = Listing.model_validate(row["listing"])
        track = _track_for(job, local, remote, residence, actual_residence=actual_residence)
        if not track or key in already_checked:
            continue
        prior = row.get("check") or {}
        current = application_status(row, now)
        if current == "open" or (prior.get("application_status") and prior.get("at")
                and datetime.fromisoformat(prior["at"]) >= now - timedelta(minutes=15)):
            continue
        fit = discovery_experience(job.description, experience_context, early=early,
                                   documented_projects=documented_projects) if experience_context else None
        if fit and fit.status == "unsuitable" and current not in blocked:
            audit[key] = ("experience_mismatch", False, fit.reason)
            continue
        _, original = posting_identity(job)
        if not (original.source_key in _BOARD_KEYS or source_name(original.source_key)
                or (original.discovery_only and discovered_ats_posting(original))
                or (track == "local" and workday_posting(original)) or current in blocked):
            audit[key] = ("unsupported", False, "No supported job-specific verification channel.")
            continue
        priority, _ = freshness(job, prior, now)
        title = job.job_title.casefold()
        senior = bool(re.search(r"\b(?:senior|staff|principal|director)\b", title))
        entry = bool(re.search(r"\b(?:junior|intern|graduate|fresher|trainee)\b", title))
        rank = {"strong": 3, "stretch": 2, "uncertain": 1}.get(fit.status, 0) if fit else 0
        strengths = len(candidate_skills & concepts(job.description))
        local_entry_priority = bool(track == "local" and early and entry and not senior)
        track_rows[track].append(((not (early and senior), rank, local_entry_priority,
                                   strengths, priority, not row.get("selection_origin"),
                                   entry if early else not entry, not job.discovery_only), key, row,
                                  original.model_copy(update={"search_track": "local"})
                                  if track == "local" and workday_posting(original) else original))
    for group in track_rows.values():
        group.sort(key=lambda item: item[0], reverse=True)
    for pair in zip_longest(track_rows["local"], track_rows["remote"]):
        for item in pair:
            if item is None:
                continue
            _, key, row, job = item
            if examined >= limit or monotonic() >= verifier.deadline:
                audit[key] = ("deadline", False, "The verification deadline was reached.") if monotonic() >= verifier.deadline else (
                    "verification_budget", False, "The verification request limit was reached.")
                continue
            examined += 1
            check = verifier.check(job)
            audit[key] = (check.application_status or "unverified", check.attempted, check.evidence)
            if evidence := availability_evidence(row, check):
                checked[key] = evidence
    return checked, examined


_BOARD_KEYS = {board.key for board in BOARDS}


def track_budget(total, track, active, *, preferred):
    if track not in active or not active:
        return 0
    return total if len(active) == 1 else total // 2 + int(total % 2 and track == preferred)


def cached_planning(states, *, now, authorized):
    for state in states.values():
        if state.get("plan"):
            return QueryPlan.model_validate(state["plan"]), None, False
    if not authorized:
        return None, "authorization_required", False
    failure = next((state for state in states.values() if state.get("planning_retry_after")
                    and (state.get("planning_format") == PLANNER_FORMAT or state.get("planning_reason") != "invalid_query_plan")), {})
    retry_after = failure.get("planning_retry_after")
    retry = not retry_after or datetime.fromisoformat(retry_after) <= now
    return None, failure.get("planning_reason") or "planning_not_admitted", retry


def _permitted(bind, user: UUID, candidate: UUID) -> bool:
    try:
        with Session(bind) as db:
            result = settings_operation(db, user, candidate, "read", {})
            return bool(result and "job_external_search" in result["consents"]
                        and (result["privacy"] or {}).get("allow_profile_processing"))
    except SQLAlchemyError:
        return False


def _remote_region(location: str) -> Region:
    from app.services.hunt_eligibility import country_for

    country = country_for(location)
    resolved = expand_location(location)
    iso = COUNTRY_CODES.get(country) or resolved.country or (location.strip().upper() if len(location.strip()) == 2 else "")
    label = country or next((name for name, code in COUNTRY_CODES.items() if code == iso), "")
    return Region(label.title(), iso, ())


def _rows(session, user, candidate, states):
    keys = list(dict.fromkeys(key for state in states.values() for key in state.get("jobs", ())))
    return memory(session, user, candidate, "postings", keys=keys)


def _track_for(job: Listing, local: Region, remote: Region, eligible_from: str, *, actual_residence="") -> str | None:
    mode = work_mode_for(job.location_text or "", job.source_work_mode)
    geography = _geography(job, eligible_from, actual_residence=actual_residence)
    if geography.restriction_evidence:
        return None
    if mode == "remote" or (job.source_key == TAVILY and job.search_track == "remote"
                            and "remote" in (job.job_title + " " + job.description).casefold()):
        if geography.incompatible:
            return None
        return "remote"
    if local.places and ((job.location_text and local.includes(job.location_text)) or
                         (job.discovery_only and job.search_track == "local" and not job.location_text
                          and local.includes(job.job_title + " " + job.description))):
        return "local"
    if (job.discovery_only and not job.location_text and not mode and job.search_track
            and (discovered_ats_posting(job) or (job.search_track == "local" and workday_posting(job)))):
        return job.search_track
    return None


def _geography(job: Listing, residence: str, *, actual_residence=""):
    mode = work_mode_for(job.location_text or "", job.source_work_mode)
    if not mode and job.source_key == TAVILY and job.search_track == "remote":
        mode = "remote"
    if actual_residence and actual_residence != residence:
        actual = assess_location(advertised=job.location_text, work_mode=mode, description=job.description,
                                 preferred="", residence=actual_residence, relocation="")
        if actual.restriction_evidence:
            return actual
    return assess_location(advertised=job.location_text, work_mode=mode, description=job.description,
                           preferred="", residence=residence, relocation="")


def reviewed_boards(states, active, local, remote, rotation):
    prior = {}
    for track in active:
        prior.update(states[track].get("board_performance", states[track].get("acquisition", {})))
    runs = max((states[track].get("runs", 0) for track in active), default=0)
    india = ("local" in active and local.country == "IN") or ("remote" in active and remote.country == "IN")
    regional = tuple(board for board in BOARDS if india and board.india_advertised)
    ordered = tuple(dict.fromkeys((*select_boards(regional, rotation), *select_boards(BOARDS, rotation))))
    relevant = [board for board in ordered if (counts := prior.get(board.key)) and
                counts["normalized"] > counts["unrelated"] + counts["outside_scope"]]
    unexplored = [board for board in ordered if board.key not in prior and (board.india_advertised or not regional)]
    return tuple(dict.fromkeys([*relevant[:2], *(unexplored[:1] if runs % 3 == 0 else [])]))


def acquisition_counts(batches, terms, local, remote, eligible_from, active, now, *, checks, rows, audit, early,
                       experience_context=None, documented_projects=(), actual_residence=""):
    counts = {}
    aliases = {}
    for canonical_key, observation in rows.items():
        for alias in observation.get("aliases", ()):
            aliases.setdefault(alias, set()).add(canonical_key)
    for provider in dict.fromkeys(batch.report.source_key for batch in batches):
        observed = [job for batch in batches if batch.report.source_key == provider for job in batch.listings]
        unique = collect_observations(observed)
        count = dict.fromkeys(("unrelated", "outside_scope", "stale", "unknown_publication", "experience_review",
                               "verification_attempted", "confirmed_open", "closed", "expired", "unable_to_verify",
                               "unsupported", "deadline", "verification_budget", "geographic_mismatch",
                               "experience_mismatch"), 0)
        verification_reasons = {}
        geography_reasons = {}
        for key, row in unique.items():
            job = Listing.model_validate(row["listing"])
            if not match_reason(job.job_title, job.description, terms):
                count["unrelated"] += 1
            elif (geography := _geography(job, eligible_from, actual_residence=actual_residence)).incompatible:
                count["outside_scope"] += 1
                count["geographic_mismatch"] += 1
                explanation = geography.restriction_evidence or next(iter(geography.gaps), "Advertised location is outside the eligible area.")
                geography_reasons[explanation[:240]] = geography_reasons.get(explanation[:240], 0) + 1
            elif _track_for(job, local, remote, eligible_from) not in active:
                count["outside_scope"] += 1
            else:
                if key not in rows:
                    matched = set().union(*(aliases.get(alias, set()) for alias in row.get("aliases", ())))
                    if len(matched) == 1:
                        key = matched.pop()
                row = rows.get(key, row)
                check = checks.get(key) or row.get("check") or {}
                priority, posted = freshness(Listing.model_validate(row["listing"]), check, now)
                count["unknown_publication"] += int(posted is None)
                count["stale"] += int(posted is not None and priority == 0)
                if experience_context:
                    fit = discovery_experience(job.description, experience_context, early=early,
                                               documented_projects=documented_projects)
                    count["experience_review"] += int(fit.status in {"stretch", "uncertain"})
                outcome = application_status({**row, "check": check}, now)
                reason, attempted, explanation = audit.get(key, ("", False, ""))
                count["verification_attempted"] += int(attempted)
                count[{"open": "confirmed_open", "unverified": "unable_to_verify"}.get(outcome, outcome)] += 1
                if reason in {"deadline", "verification_budget", "unsupported", "experience_mismatch"}:
                    count[reason] += 1
                if explanation:
                    verification_reasons[explanation] = verification_reasons.get(explanation, 0) + 1
        counts[provider] = {**count, "normalized": len(unique), "duplicate_records": len(observed) - len(unique),
                            "verification_reasons": verification_reasons, "geography_reasons": geography_reasons}
    return counts


def search(bind, *, user: UUID, candidate: UUID, master: UUID, version: int, profile: CandidateResume,
           roles, location: str, remote_location: str, mode: str, employment: str, relocation: str,
           incremental: bool, ai_authorized: bool, admission: ExternalExecutionAdmission,
           role_preference: str = "", confirmed: tuple[EligibleFact, ...] = (),
           residence_override: str = "", local_only: bool = False) -> tuple[dict, dict]:
    now = datetime.now(UTC)
    experience_context = CandidateMatchContext.from_facts(confirmed, as_of=now.date())
    early = early_career_evidence(profile, experience_context.experience,
                                  titles=(item.role_title for item in roles), employment=employment)
    candidate_skills = candidate_concepts(profile)
    projects = profile.documented_projects()
    eligible_from = remote_location or profile.location
    local, remote = expand_location(location or profile.location, profile.location), _remote_region(eligible_from)
    permitted = _permitted(bind, user, candidate)
    name = profile.name.casefold().strip()
    roles = tuple(role for role in roles if search_label(role.role_title)
                  and (not name or name not in role.role_title.casefold()))
    initial_titles = tuple(role.role_title for role in roles)
    scopes = {
        track: scope_key(track, version=version, master=master, roles=initial_titles, region=region,
                         work_mode=mode, employment=employment, relocation=relocation,
                         authorized=(permitted, ai_authorized), remote_override=remote_location or residence_override,
                         residence=residence_override)
        for track, region in (("local", local), ("remote", remote))
        if (track == "local" and mode != "remote") or (track == "remote" and mode not in {"on-site", "hybrid"})
    }
    with Session(bind) as session:
        previous = memory(session, user, candidate, "scopes", keys=list(scopes.values()))
        previous_rows = _rows(session, user, candidate, previous)
    states = {track: previous.get(key, {}) for track, key in scopes.items()}
    local_keys = set(states.get("local", {}).get("jobs", ()))
    previous_verification_rows = ({k: row for k, row in previous_rows.items() if k in local_keys}
                                  if local_only else previous_rows)
    active = [track for track, state in states.items()
              if (not local_only or track == "local")
              and (incremental or not is_fresh(state, now=now, seconds=settings.hunt_freshness_seconds))]

    plan, reason, attempt = cached_planning(states, now=now, authorized=ai_authorized)
    if attempt:
        # Admission checks the whole configured provider timeout before dispatch.
        # Give planning its own window so collection cannot consume that allowance.
        prior_active = active
        plan, reason = build_query_plan(admission.bounded(monotonic() + min(
                                        75, settings.llm_request_timeout_seconds * min(2, admission.limits().attempts) + 10)),
                                        ExecutionScope(user, candidate, master, "job_query_planning"),
                                        profile, initial_titles, authorized=True, confirmed=confirmed)
        if plan:
            active = [track for track in states if not local_only or track == "local"]
        if not prior_active and not plan:
            active = []
    deadline = monotonic() + 74
    planned_roles = tuple(plan.roles) if plan else roles
    if roles:
        # Keep the first confirmed or user-selected role before AI variants.
        primary = roles[0]
        planned_roles = (primary, *(role for role in planned_roles if (
            role.role_title.casefold() != primary.role_title.casefold()
            and (not role_preference or focused_role_matches(role_preference, role.role_title))
        )))
    context = Context(version, tuple([*planned_roles, *[role for role in roles if (
        role.role_title.casefold() not in {item.role_title.casefold() for item in planned_roles}
        and (not role_preference or focused_role_matches(role_preference, role.role_title))
    )]]))
    reports, run_batches, discovered = [], [], {}
    checks, verification_audit = {}, {}
    backfill_requests = 0
    verification_attempts = 0
    duplicates = 0
    acquisition = {}
    request_trace = []
    terms = plan_terms(context.roles)
    if active and context.roles:
        tasks, extras = [], []
        for track in active:
            region = local if track == "local" else remote
            state = states[track]
            if permitted:
                tasks.extend(choose_tasks(track, region, context.roles, state.get("queries", {}), now=now,
                                          freshness=settings.hunt_freshness_seconds, incremental=incremental,
                                          early=early, rotation=state.get("runs", 0), employment=employment, preferred_role=role_preference,
                                          jsearch=track_budget(settings.jsearch_pages_per_hunt, track, active, preferred="local"),
                                          indeed=track_budget(settings.indeed_pages_per_hunt, track, active, preferred="remote"),
                                          tavily=track_budget(settings.tavily_requests_per_hunt, track, active, preferred="remote"),
                                          local_focus=local_only))
            scope_roles = [role for role in planned_roles if getattr(role, "track", "both") in {track, "both"}]
            if scope_roles:
                offset = (2 + state.get("runs", 0)) % len(scope_roles) if track == "remote" else 0
                scope_roles = scope_roles[offset:] + scope_roles[:offset]
            for role in scope_roles[:6]:
                country = next((name for name, code in COUNTRY_CODES.items() if code == region.country), "")
                market = country if track == "local" or len(extras) % 2 == 0 else ""
                extras.append(SearchQuery(role.role_title, region.label if track == "local" else "", market,
                                          track == "remote", "entry-level" if early else "", employment))
        rotation = candidate.int + sum(state.get("runs", 0) for state in states.values())
        boards = reviewed_boards(states, active, local, remote, rotation)
        compact = tuple(dict.fromkeys(phrase for task in tasks if local_only and task.track == "local"
                                       for phrase in search_variants(task.role)))
        terms = (*terms, *compact)
        with httpx.Client(timeout=httpx.Timeout(6, connect=3), trust_env=False, follow_redirects=False) as client:
            reviewed_deadline = min(monotonic()+20, deadline-24)
            public = HuntSources(client, deadline=reviewed_deadline)
            providers = SearchProviders(client, deadline=deadline-24,
                jsearch_key=settings.jsearch_api_key.get_secret_value() if settings.jsearch_api_key else "",
                indeed_key=settings.indeed_api_key.get_secret_value() if settings.indeed_api_key else "",
                tavily_key=settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else "")
            reviewed_queries = tuple(q for q in extras if not q.remote or permitted)
            first, reserve = provider_waves(tasks, jsearch_limit=settings.jsearch_pages_per_hunt,
                                           tavily_limit=settings.tavily_requests_per_hunt,
                                           indeed_limit=settings.indeed_pages_per_hunt,
                                           local_hubs=local_search_hubs(local) if "local" in active else ())
            if local_only:
                first, reserve = reserve_employer_slots(first, reserve)
            reviewed_batches = []

            def capture_sources(results):
                reviewed_batches.extend(SearchBatch(report, listings) for report, listings in results)

            with ThreadPoolExecutor(max_workers=2) as pool:
                external = pool.submit(providers.search, first, remote="remote" in active,
                                       admitted=lambda: _permitted(bind, user, candidate))
                result = discover(lambda: context, boards, PublicBoards(client, deadline=reviewed_deadline), result_limit=None,
                    observe_sources=capture_sources, extra_phrases=compact,
                    extra_sources=lambda: public.search(reviewed_queries, lambda title: bool(match_reason(title, "", terms))))
                run_batches = external.result()
            def candidates(batches):
                external_listings = [job for batch in batches for job in batch.listings
                                     if match_reason(job.job_title, job.description, terms)]
                return [job for job in [*result.jobs, *external_listings]
                        if (not role_preference or focused_role_matches(role_preference, job.job_title))
                        and _track_for(job, local, remote, eligible_from, actual_residence=profile.location) in active]

            relevant = candidates(run_batches)
            discovered = collect_observations(relevant)
            pool_rows = _verification_rows(previous_verification_rows, discovered)
            verifier = ApplicationVerifier(client, deadline=min(monotonic() + 5, deadline - 8) if reserve else deadline)
            checks, verification_attempts = verify_observations(
                verifier, pool_rows, local, remote, eligible_from, early=early, limit=12, audit=verification_audit,
                experience_context=experience_context, candidate_skills=candidate_skills, documented_projects=projects,
                actual_residence=profile.location)
            active_count = sum(
                application_status({**row, "check": checks.get(key, row.get("check"))}, now) == "open"
                and freshness(Listing.model_validate(row["listing"]), checks.get(key) or row.get("check") or {}, now)[0] > 0
                for key, row in pool_rows.items()
            )
            local_open_count = 0
            for key, row in pool_rows.items():
                job = Listing.model_validate(row["listing"])
                observed = checks.get(key) or row.get("check") or {}
                if (_track_for(job, local, remote, eligible_from, actual_residence=profile.location) == "local"
                        and application_status({**row, "check": observed}, now) == "open"
                        and freshness(job, observed, now)[0] > 0):
                    local_open_count += 1
            used_queries = {key for state in states.values() for key, entry in state.get("queries", {}).items()
                            if datetime.fromisoformat(entry["at"]) >= now - timedelta(seconds=settings.hunt_freshness_seconds)}
            used_queries.update(batch.task.key for batch in run_batches if batch.task)
            replacements = backfill_tasks(reserve, checks, active_count=active_count, batches=run_batches,
                                          history=used_queries, expand=True, local_open_count=local_open_count)
            lookup_outcomes = {}
            if replacements and deadline - monotonic() >= 13:
                providers.deadline = deadline - 8
                slots = [index for index, task in enumerate(replacements)
                         if task.provider == TAVILY and task.track == "local"]
                lookups = {}
                if local_only and slots and verification_attempts < 18:
                    prior = {key for key, value in states.get("local", {}).get("verification_outcomes", {}).items()
                             if value in LOOKUP_OUTCOMES}
                    targets = employer_lookup_tasks(
                        pool_rows, verification_audit, early=early, country=replacements[slots[0]].country,
                        limit=len(slots), prior=prior)
                    for slot, (key, job, task) in zip(slots, targets):
                        replacements[slot] = task
                        lookups[task.key] = (key, job)
                extra = providers.search(replacements, remote=False,
                                         admitted=lambda: _permitted(bind, user, candidate))
                backfill_requests = sum(batch.report.attempted for batch in extra)
                broad_extra = [batch for batch in extra if not batch.task or batch.task.key not in lookups]
                run_batches.extend(broad_extra)
                relevant = candidates(run_batches)
                discovered = collect_observations(relevant)
                for batch in extra:
                    if not batch.task or batch.task.key not in lookups:
                        continue
                    run_batches.append(batch)
                    key, job = lookups[batch.task.key]
                    if batch.report.error or not batch.report.attempted:
                        lookup_outcomes[key] = ("official_lookup_unavailable", False, "")
                        continue
                    found, count, outcome = exact_employer_opening(
                        job, batch.listings, ApplicationVerifier(client, deadline=deadline),
                        limit=18-verification_attempts)
                    verification_attempts += count
                    if found and (evidence := availability_evidence(pool_rows[key], found)):
                        checks[key] = evidence
                    lookup_outcomes[key] = (outcome, bool(count), found.evidence if found else "")
            additional, attempts = verify_observations(
                ApplicationVerifier(client, deadline=deadline), _verification_rows(previous_verification_rows, discovered), local, remote, eligible_from,
                early=early, limit=18-verification_attempts, audit=verification_audit, already_checked=checks,
                experience_context=experience_context, candidate_skills=candidate_skills, documented_projects=projects,
                actual_residence=profile.location)
            checks.update(additional)
            verification_attempts += attempts
            verification_audit.update(lookup_outcomes)
            reports = [report.model_dump() for report in result.sources] + [batch.report.model_dump() for batch in run_batches]
            duplicates = result.duplicate_count + len(relevant) - len(discovered)
            acquisition = acquisition_counts([*reviewed_batches, *run_batches], terms, local, remote,
                eligible_from, active, datetime.now(UTC), checks=checks,
                rows=_verification_rows(previous_rows, discovered), audit=verification_audit, early=early,
                experience_context=experience_context, documented_projects=projects, actual_residence=profile.location)
            request_trace = [*public.remote_requests, *(dict(batch.diagnostic, provider=batch.report.source_key)
                                                       for batch in run_batches if batch.diagnostic)]
    elif previous_verification_rows:
        with httpx.Client(timeout=httpx.Timeout(6, connect=3), trust_env=False, follow_redirects=False) as client:
            checks, verification_attempts = verify_observations(
                ApplicationVerifier(client, deadline=monotonic()+18), previous_verification_rows, local,
                remote, eligible_from, early=early, limit=18, audit=verification_audit,
                experience_context=experience_context, candidate_skills=candidate_skills, documented_projects=projects,
                actual_residence=profile.location)

    with Session(bind) as session, session.begin():
        aliases = memory(session, user, candidate, "aliases",
                         keys=list(dict.fromkeys(alias for row in discovered.values() for alias in row["aliases"])))
        resolved = remembered_identities(discovered, aliases)
        previously_seen = set()
        for key, value in discovered.items():
            established = {aliases[alias] for alias in value["aliases"] if alias in aliases}
            if len(established) == 1:
                old_key = next(iter(established))
                resolved_key = key if key in resolved else old_key
                previously_seen.add(resolved_key)
                if key == resolved_key:
                    continue
                if key in checks:
                    checks.setdefault(resolved_key, checks.pop(key))
                if key in verification_audit:
                    verification_audit.setdefault(resolved_key, verification_audit.pop(key))
        duplicates += len(discovered) - len(resolved)
        discovered = resolved
        old = memory(session, user, candidate, "postings", keys=list(discovered))
        remembered = _rows(session, user, candidate, states)
        for key, data in discovered.items():
            if previous_posting := old.get(key):
                data["sources"] = (previous_posting["sources"] + [
                    source for source in data["sources"] if source not in previous_posting["sources"]])[-10:]
                data["aliases"] = list(dict.fromkeys([*previous_posting["aliases"], *data["aliases"]]))[-10:]
                if previous_posting["quality"] > data["quality"]:
                    for field in ("listing", "quality", "content_hash"):
                        data[field] = previous_posting[field]
                prior = previous_posting.get("check")
                if prior and (previous_posting.get("content_hash") == data["content_hash"]
                              or prior.get("application_status") in {"closed", "expired"}):
                    data["check"] = prior
        def discovery_priority(item):
            key, data = item
            observed = checks.get(key) or data.get("check") or {}
            job = Listing.model_validate(data["listing"])
            fit = discovery_experience(job.description, experience_context, early=early, documented_projects=projects)
            return (observed.get("application_status") == "open",
                    {"strong": 3, "stretch": 2, "uncertain": 1, "unsuitable": 0}[fit.status],
                    freshness(job, observed, datetime.now(UTC))[0])

        discovered = dict(sorted(discovered.items(), key=discovery_priority, reverse=True)[:200])
        local_prior = {key: value for key, value in states.get("local", {}).get("verification_outcomes", {}).items()
                       if value in LOOKUP_OUTCOMES and key not in checks
                       and verification_audit.get(key, ("",))[0] in {"", "unsupported"}}
        deferred = {**{key: outcome for key, (outcome, _, _) in verification_audit.items()
                       if outcome in LOOKUP_OUTCOMES | {"unsupported", "verification_budget", "deadline"}},
                    **local_prior}
        if not active:
            deferred = {**{key: value for state in states.values()
                           for key, value in state.get("verification_outcomes", {}).items()
                           if key not in verification_audit}, **deferred}
        for track in active:
            state = states[track]
            queries = state.get("queries", {})
            update_coverage([batch for batch in run_batches if batch.task and batch.task.track == track], queries, now)
            fresh = [key for key, value in discovered.items() if _track_for(
                Listing.model_validate(value["listing"]), local, remote, eligible_from,
                actual_residence=profile.location) == track]
            old_keys = [key for key in state.get("jobs", []) if key in remembered
                        and datetime.fromisoformat(remembered[key]["last_seen"]) >= now - timedelta(days=30)
                        and (not local_only or track != "local" or match_reason(
                            remembered[key]["listing"]["job_title"], remembered[key]["listing"].get("description", ""), terms
                        ))]
            states[track] = {"last_searched": now.isoformat(), "runs": state.get("runs", 0) + 1,
                             "plan": plan.model_dump() if plan else None, "planning_format": PLANNER_FORMAT,
                             "planning_retry_after": ((now + timedelta(seconds=120)).isoformat() if attempt and not plan
                                                       else state.get("planning_retry_after")),
                             "planning_reason": reason, "queries": dict(list(queries.items())[-500:]),
                             "jobs": list(dict.fromkeys([*fresh, *old_keys]))[:140], "reports": reports,
                             "acquisition": acquisition, "requests": request_trace,
                             "verification_outcomes": {key: value for key, value in deferred.items()
                                                       if key in fresh or key in old_keys},
                             "board_performance": {**state.get("board_performance", {
                                 key: value for key, value in state.get("acquisition", {}).items() if key in _BOARD_KEYS
                             }), **{key: value for key, value in acquisition.items() if key in _BOARD_KEYS}}}
        identifier = str(uuid4())
        summary = {"search_id": identifier, "searched_at": now.isoformat() if active else max((state.get("last_searched", "") for state in states.values()), default=""),
                   "cached": not active, "planning": "llm" if plan else "limited_fallback", "planning_reason": reason,
                   "local_only": local_only, "local_location": local.label, "nearby": list(local.places), "remote_region": remote.label,
                   "remote_override": remote_location, "residence_override": residence_override,
                   "work_mode": mode, "employment_type": employment,
                   "relocation": relocation, "role_preference": role_preference, "early_career": early,
                   "roles": [role.role_title for role in context.roles],
                   "providers": reports or next((state["reports"] for state in states.values() if state.get("reports")), []),
                   "requests": request_trace if active else next(
                       (state["requests"] for state in states.values() if state.get("requests")), []),
                   "verification_outcomes": deferred,
                   "acquisition": acquisition if active else next(
                       (state["acquisition"] for state in states.values() if state.get("acquisition")), {}),
                   "new_keys": [key for key in discovered if key not in old and key not in previously_seen],
                   "duplicates": duplicates,
                   "jsearch_requests": sum(batch.report.source_key == JSEARCH and batch.report.attempted for batch in run_batches),
                   "indeed_requests": sum(batch.report.source_key == INDEED and batch.report.attempted for batch in run_batches),
                   "tavily_requests": sum(batch.report.source_key == TAVILY and batch.report.attempted for batch in run_batches),
                   "tavily_reported_credits": sum(batch.credits for batch in run_batches if batch.credits is not None)
                       if any(batch.credits is not None for batch in run_batches) else None,
                   "automatic_selected": 0, "packages_prepared": 0, "packages_reused": 0,
                   "verification_attempts": verification_attempts, "verification_confirmed": sum(
                       item["application_status"] == "open" for item in checks.values()),
                   "backfill_requests": backfill_requests, "preparation_failures": 0}
        saved = memory(session, user, candidate, "save", version=version, session=identifier, active=scopes, summary=summary,
                       scopes=[{"track": track, "key": scopes[track], "state": states[track] if track in active else {
                           **states[track], "planning_reason": reason, "planning_format": PLANNER_FORMAT,
                           "planning_retry_after": (now + timedelta(seconds=120)).isoformat(),
                       }} for track in (states if attempt and not plan else active)],
                       postings=[{"key": key, "data": data} for key, data in discovered.items()])
        if not saved or saved.get("error"):
            raise SearchScopeChanged
        for key, evidence in checks.items():
            selection(session, user, candidate, "check", key=key, check=evidence)
        rows = _rows(session, user, candidate, states)
    return {"summary": summary, "states": states, "rows": rows}, {"roles": context.roles, "local": local, "eligible_from": eligible_from}


def _verification_rows(previous, discovered):
    result = dict(previous)
    for key, data in discovered.items():
        row = previous.get(key, {})
        prior = row.get("check") or {}
        keep = (row.get("content_hash") == data["content_hash"] or
                prior.get("application_status") in {"closed", "expired"})
        result[key] = {**row, **data, "check": prior if keep else None}
    return result
