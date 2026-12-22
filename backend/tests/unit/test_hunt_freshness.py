from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.integrations.hunt_search_providers import INDEED, TAVILY
from app.integrations.job_boards import Listing
from app.services.hunt_freshness import freshness
from app.services.hunt_memory import application_status, posting_identity
from app.integrations.hunt_sources import REMOTE, CAREER_SITES, _kpit, public_identity
from app.services.candidate_resume import CandidateResume
from app.services import hunt_applications
from lxml import html

NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)


def vacancy(**values):
    return Listing(source_key=INDEED, external_job_id="1", source_url="https://indeed.com/viewjob?jk=1",
                   job_title="Payroll Analyst", company_name="Example", description="Reconcile spreadsheets.",
                   retrieved_at=NOW, source_updated_at=NOW).model_copy(update=values)


@pytest.mark.parametrize(("days", "priority"), [(0, 5), (2, 4), (7, 3), (8, 2), (30, 2), (31, 0), (365, 0)])
def test_publication_age_ignores_retrieval_update_and_indeed_false_expiry(days, priority):
    item = vacancy(posted_at=NOW - timedelta(days=days), source_expired=False)
    assert freshness(item, {}, NOW) == (priority, item.posted_at)


def test_legacy_indexed_page_date_and_future_date_are_not_publication_dates():
    assert freshness(vacancy(source_key=TAVILY, posted_at=NOW), {}, NOW) == (0, None)
    assert freshness(vacancy(posted_at=NOW + timedelta(days=1)), {}, NOW) == (0, None)


def test_old_vacancy_exception_requires_verified_current_employer_deadline():
    item = vacancy(posted_at=NOW - timedelta(days=365))
    evidence = {"application_status": "open", "at": NOW.isoformat()}
    assert freshness(item, evidence, NOW)[0] == 0
    employer = item.model_copy(update={"source_key": "greenhouse:global:example", "expires_at": NOW + timedelta(days=5)})
    evidence["listing"] = employer.model_dump(mode="json")
    assert freshness(item, evidence, NOW)[0] == 1
    assert freshness(item, evidence, NOW + timedelta(minutes=16))[0] == 0
    assert application_status({"listing": vacancy(source_expired=True).model_dump(mode="json")}, NOW) == "expired"


def test_undated_platform_open_is_distinguished_from_a_freshly_posted_job():
    url = "https://himalayas.app/companies/example/jobs/payroll-analyst"
    job = vacancy(source_key=REMOTE, source_url=url, source_updated_at=NOW,
                  apply_url=url+"?utm_source=api", expires_at=NOW+timedelta(days=5))
    evidence = {"application_status": "open", "at": NOW.isoformat(), "source": url, "listing": job.model_dump(mode="json")}
    assert freshness(job, evidence, NOW) == (1, None)
    assert freshness(job, {**evidence, "source": ""}, NOW) == (0, None)
    assert freshness(job, evidence, NOW+timedelta(minutes=16)) == (0, None)


def test_automatic_selection_reuses_authoritative_status_for_verified_undated_job(monkeypatch):
    now = datetime.now(UTC)
    url = "https://himalayas.app/companies/example/jobs/payroll-analyst"
    job = vacancy(source_key=REMOTE, source_url=url, external_job_id=public_identity(url),
                  apply_url=url, expires_at=now+timedelta(days=5), posted_at=None,
                  location_text="Worldwide remote", source_work_mode="remote")
    listing = job.model_dump(mode="json")
    key, _ = posting_identity(job)
    row = {"listing": listing, "check": {"application_status": "open", "at": now.isoformat(),
                                       "source": url, "listing": listing}}
    calls = []

    def run(snapshot, resume, context, preferences, *, discover_jobs, verify, **kwargs):
        found, = discover_jobs(context).jobs
        assert verify(found).application_source == url
        calls.append(found)
        return {"failures": 0, "selection_reasons": {}, "eligibility_review": []}

    session = SimpleNamespace(begin=nullcontext)
    monkeypatch.setattr(hunt_applications, "Session", lambda _: nullcontext(session))
    monkeypatch.setattr(hunt_applications, "selection", lambda *args, **kwargs: row)
    monkeypatch.setattr(hunt_applications, "run_hunt", run)
    hunt_applications.prepare_selection(None, uuid4(), uuid4(), SimpleNamespace(profile_version=1), "",
                                        CandidateResume("Candidate", location="India"), (),
                                        [{"key": key, "track": "remote"}], local=None, eligible_from="India",
                                        work_mode="", employment="", relocation="", limit=1)
    assert len(calls) == 1


def test_kpit_extracts_publication_and_deadline_from_each_card():
    site = next(site for site in CAREER_SITES if site.host == "kpitexperts.com")
    page = html.fromstring("""
      <main><p>Posted 01 Dec 2026</p>
      <article class="job" data-loc="On-site · Mohali"><h3>Backend Engineer</h3>
        <p>Fresher · Posted 04 Dec 2026 <span>Last date to apply</span><span>25 Dec 2026</span></p>
        <p>Build APIs and maintain project documentation. Candidates may contribute to system maintenance.</p>
      </article>
      <article class="job"><h3>Payroll Analyst</h3><p>Posted 09 Dec 2026</p>
        <p>Last date to apply 27 Dec 2026</p>
        <p>Prepare and reconcile payroll reports for the team and document confirmed adjustments.</p></article>
      </main>
    """)
    jobs = _kpit(site, f"https://{site.host}/careers/", page, NOW)
    assert [(job.posted_at.day, job.expires_at.day) for job in jobs] == [(4, 26), (9, 28)]


def test_fresh_index_timestamp_conflicting_with_older_job_title_is_unconfirmed():
    listing = vacancy(source_key="jsearch:global:search", discovery_only=True,
                      job_title="Example employer 3 months ago Payroll Analyst", posted_at=NOW-timedelta(days=1))
    assert freshness(listing, {}, NOW) == (0, None)
