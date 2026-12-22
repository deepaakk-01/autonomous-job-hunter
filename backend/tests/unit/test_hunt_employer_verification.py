from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.integrations.job_boards import Listing
from app.integrations.job_verification import SourceCheck
from app.integrations.hunt_search_providers import INDEED, TAVILY, SearchTask
from app.services.hunt_employer_verification import employer_lookup_tasks, exact_employer_opening, reserve_employer_slots


def listing(**updates):
    now = datetime.now(UTC)
    data = dict(source_key="indeed", external_job_id="1", company_name="Northstar Pvt Ltd",
                job_title="Junior Python Developer (Zirakpur)", location_text="Zirakpur, Punjab",
                description="Build Python services", source_url="https://in.indeed.com/viewjob?jk=12345678",
                search_track="local", posted_at=now, retrieved_at=now)
    return Listing(**{**data, **updates})


def official(tenant="northstar", posting="123"):
    return listing(source_url=f"https://job-boards.greenhouse.io/{tenant}/jobs/{posting}")


def verifier_for(current=None, state="open"):
    return SimpleNamespace(check=lambda job: SourceCheck(
        availability="verified_open" if state == "open" else "unavailable",
        application_status=state, checked_at=datetime.now(UTC), evidence="Employer response",
        application_source=job.source_url, listing=current, attempted=True,
    ))


def test_targets_an_unchecked_local_lead_using_public_job_labels_only():
    lead = listing()
    result = employer_lookup_tasks({"a": {"listing": lead.model_dump()}}, {"a": ("unsupported",)}, early=True)
    key, _, search = result[0]
    assert key == "a"
    assert search.role == "Junior Python Developer Northstar Pvt Ltd"
    assert search.place == "Zirakpur"
    assert search.track == "local"
    assert search.intent == "employer_ats"


def test_exact_apply_evidence_is_returned_for_matching_employer_title_and_city():
    current = listing(job_title="Junior Python Developer", source_url=official().source_url)
    match, attempts, status = exact_employer_opening(listing(), [official()], verifier_for(current), limit=2)
    assert (attempts, status) == (1, "open")
    assert match.application_source == official().source_url


@pytest.mark.parametrize("overrides", [
    {"job_title": "Senior Python Developer"},
    {"location_text": "Zirakpur Heights, United States", "source_work_mode": "remote"},
    {"location_text": "Bengaluru"},
    {"location_text": None},
])
def test_wrong_or_missing_official_identity_remains_unverified(overrides):
    current = listing(**overrides)
    assert exact_employer_opening(listing(), [official()], verifier_for(current), limit=2) == (
        None, 1, "official_match_uncertain")


def test_rejects_other_tenants_and_general_careers_pages():
    assert exact_employer_opening(listing(), [official("other"), listing(source_url="https://northstar.com/careers")],
                                  verifier_for(listing()), limit=2) == (None, 0, "official_match_not_found")


def test_ambiguous_and_closed_search_hits_cannot_change_the_board_listing_status():
    assert exact_employer_opening(listing(), [official(), official(posting="234")],
                                  verifier_for(listing()), limit=2) == (None, 2, "official_match_uncertain")
    assert exact_employer_opening(listing(), [official()], verifier_for(state="closed"), limit=2) == (
        None, 1, "official_match_uncertain")
    closed = listing(source_closed=True)
    assert employer_lookup_tasks({"a": {"listing": closed.model_dump()}}, {"a": ("unsupported",)}, early=True) == []



def test_prior_checked_leads_rotate_and_distinct_targets_are_capped():
    jobs = {
        "old": listing(company_name="Previous Employer"),
        "a": listing(company_name="Next Employer"),
        "duplicate": listing(company_name="Next Employer"),
        "b": listing(company_name="Another Employer"),
        "c": listing(company_name="Fourth Employer"),
        "senior": listing(company_name="Senior Employer", job_title="Senior Python Developer"),
    }
    rows = {key: {"listing": job.model_dump()} for key, job in jobs.items()}
    picks = employer_lookup_tasks(rows, {key: ("unsupported",) for key in rows},
                                  early=True, limit=5, prior={"old"})
    assert len(picks) == 3
    assert {job.company_name for _, job, _ in picks} == {"Next Employer", "Another Employer", "Fourth Employer"}


def test_budget_keeps_portals_and_city_coverage():
    broad = [SearchTask(TAVILY, "local", title, "Pune", "IN") for title in ("A", "B", "C")]
    portal = SearchTask(TAVILY, "local", "D", "Pune", "IN", site="naukri.com")
    other_city = SearchTask(TAVILY, "local", "E", "Mumbai", "IN")
    other_provider = SearchTask(INDEED, "local", "F", "Pune", "IN")
    spare = SearchTask(TAVILY, "local", "G", "Pune", "IN")
    before = [*broad, portal, other_city, other_provider]
    first, reserve = reserve_employer_slots(before, [spare])
    assert len(reserve) == 3
    assert len(first) + len(reserve) == len(before) + 1
    assert portal in first and other_city in first and other_provider in first
