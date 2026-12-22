from dataclasses import replace
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from uuid import UUID

from app.agents.job_search import Opportunity, OpportunityPool, SearchContext, discovery_decision, select_opportunities
from app.agents.role_context import CandidateSnapshot, EligibleFact
from app.services import job_search
from app.services.role_suggestions import StoredRole
from .test_job_matching import listing


def test_selects_role_diversity_with_bounded_batch_and_preserves_uncertain_listings():
    now = datetime.now(UTC)
    facts = (EligibleFact(UUID(int=3), "employment_experience",
                         json.dumps({"summary": "Total professional experience: 2 years", "details": []})),)
    profile = CandidateSnapshot(UUID(int=1), UUID(int=2), 1, facts)

    def role(number, title):
        return StoredRole(UUID(int=number), 1, title, (), "Synthetic role", Decimal("0.90"), "suggested", now, now, ())

    def posting(number, title, description="", ready=False, **changes):
        return Opportunity(listing(number, job_title=title, description=description, **changes), ready)

    roles = (role(1, "Data Analyst"), role(2, "Payroll Analyst"))
    rows = (
        posting(30, "Data Analyst", ready=True, listing_status="verified_open"),
        posting(31, "Data Analyst", "5 years of professional experience is required."),
        posting(29, "Data Analyst", "2 years of professional experience is required."),
        posting(35, "Payroll Analyst"),
        posting(36, "Payroll Analyst", "Submit an application fee."),
        posting(37, "Payroll Analyst", source_status="expired"),
        posting(40, "Marketing Director", listing_status="verified_open"),
        posting(38, "Payroll Analyst", ready=True, is_current=False),
    )
    context = SearchContext(profile, roles)
    selected = select_opportunities(OpportunityPool(rows, len(rows)), context, limit=3)
    assert [item.listing.job_id.int for item in selected] == [30, 35, 29]
    assert "compatible_analysis" in selected[0].signals
    assert selected[1].listing.listing_status == "uncertain"
    assert not select_opportunities(OpportunityPool(rows, len(rows)), SearchContext(profile, ()))


def test_candidate_seniority_uses_confirmed_occupation_and_separates_geography():
    now = datetime.now(UTC)
    role = StoredRole(UUID(int=7), 1, "Senior Payroll Analyst", (), "Fixture", Decimal('0.9'), "suggested", now, now, ())
    senior = Opportunity(listing(1, job_title="Senior Payroll Analyst", description="Manage payroll."), False)
    junior = Opportunity(listing(2, job_title="Junior Payroll Analyst", description="Remote only in Canada, excluding Quebec."), False)
    rows = OpportunityPool((senior, junior), 2)

    def context(category, summary):
        fact = EligibleFact(UUID(int=4), category, json.dumps({"summary": summary, "details": []}))
        return SearchContext(CandidateSnapshot(UUID(int=1), UUID(int=2), 1, (fact,)), (role,))

    experienced = select_opportunities(rows, context("employment_experience", "Senior Payroll Analyst"), now=now)
    assert experienced[0].listing.job_id == senior.listing.job_id
    assert {"seniority_supported", "related_professional_evidence"} <= set(experienced[0].signals)
    junior_profile = select_opportunities(rows, context("project", "Payroll Analyst project"), now=now)
    assert junior_profile[0].listing.job_id == junior.listing.job_id
    assert {"advertised_location_restriction", "related_internship_or_project"} <= set(junior_profile[0].signals)
    assert "seniority_unverified" in junior_profile[1].signals and "explicit_duration_gap" not in junior_profile[1].signals


def test_prior_failures_yield_to_unreviewed_listings_but_remain_available_for_retry():
    now = datetime.now(UTC)
    profile = CandidateSnapshot(UUID(int=1), UUID(int=2), 1, ())
    role = StoredRole(UUID(int=7), 1, "Payroll Analyst", (), "Fixture", Decimal('.9'), "suggested", now, now, ())
    ctx = SearchContext(profile, (role,))
    rows = tuple(Opportunity(listing(i, job_title="Payroll Analyst", retrieved_at=now), False) for i in range(20, 27))
    first = select_opportunities(OpportunityPool(rows, 7), ctx, limit=2, now=now)
    attempted = {item.listing.job_id for item in first}
    next_rows = tuple(replace(item, last_seen=1, prior_analysis="failed") if item.listing.job_id in attempted else item for item in rows)
    second = select_opportunities(OpportunityPool(next_rows, 7), ctx, limit=2, now=now)
    assert attempted.isdisjoint({item.listing.job_id for item in second})
    retry = select_opportunities(OpportunityPool(next_rows, 7), ctx, limit=7, now=now)
    assert {item.listing.job_id for item in retry[-2:]} == attempted


def test_discovery_checks_freshness_unprocessed_roles_and_scan_windows():
    now = datetime.now(UTC)
    rows = tuple(Opportunity(listing(i, retrieved_at=now), False, role_id=UUID(int=1)) for i in range(15, 19))
    stale = tuple(replace(item, listing=item.listing.model_copy(update={"retrieved_at": now-timedelta(days=8)})) for item in rows)
    tried = tuple(replace(item, prior_analysis="incomplete") for item in rows)
    assert discovery_decision(OpportunityPool(stale, 4), stale, roles=1, now=now) == (True, "refresh_stale_pool")
    assert discovery_decision(OpportunityPool(rows, 4), rows, roles=1, now=now) == (False, "fresh_unprocessed_jobs")
    assert discovery_decision(OpportunityPool(tried, 104), tried, roles=2, now=now) == (False, "rotate_saved_pool")
    assert discovery_decision(OpportunityPool(tried, 104, offset=80), tried, roles=2, now=now) == (True, "refresh_no_unprocessed_jobs")
    single_role = (replace(rows[0], analysis_ready=True), *rows[1:])
    assert discovery_decision(OpportunityPool(single_role, 4), single_role, roles=2, now=now) == (True, "refresh_low_role_diversity")
    assert discovery_decision(OpportunityPool(stale, 4, last_discovery=now), stale, roles=1, now=now) == (False, "discovery_recently_attempted")


def test_saved_scan_rotates_all_pages_and_refresh_does_not_reset_cursor(monkeypatch):
    offsets = []
    rows = [{"job_id": UUID(int=number)} for number in range(1, 105)]

    def read(*args, offset=0, limit):
        if args[-1] == "history":
            return {"runs": []}
        offsets.append(offset)
        return {"total": len(rows), "jobs": rows[offset:offset + limit]}

    monkeypatch.setattr(job_search, "read_discovery", read)
    monkeypatch.setattr(job_search, "configuration", lambda settings: ({}, "test"))
    store = SimpleNamespace(context=lambda session, job: listing(job.int),
                            read_saved=lambda session, job, key: {"analysis": None, "history": []})
    expected = SearchContext(None, ())
    search = SimpleNamespace(engine=None, user=UUID(int=1000), candidate=UUID(int=2000), validation=store,
                             _reader=nullcontext, _context=lambda session: expected)
    rotation = job_search._Rotation()

    def scan(*, refreshed=False):
        return job_search.JobSearch._saved(search, expected, rotation, refreshed=refreshed)

    assert len(scan().rows) == 40
    assert len(scan(refreshed=True).rows) == 40
    assert len(scan().rows) == 40
    assert len(scan().rows) == 24
    assert len(scan().rows) == 40
    assert offsets == [0, 0, 40, 80, 0]
