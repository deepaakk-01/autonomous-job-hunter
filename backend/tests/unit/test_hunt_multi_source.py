from datetime import UTC, datetime, timedelta
import json
from time import monotonic
from uuid import uuid4

import httpx

from app.agents.job_discovery import Context, discover
from app.agents.job_hunt import HuntPreferences, SearchRole, run_hunt
from app.agents.role_context import CandidateSnapshot
from app.integrations.hunt_sources import HuntSources, REMOTE, _remote_listing
from app.integrations.job_boards import BOARDS, Listing, SourceReport
from app.integrations.job_verification import SourceCheck
from app.services.hunt_eligibility import assess_location, country_for, locality_matches, metro_matches
from app.services.hunt_search_plan import plan_search


def test_search_plan_respects_preferences_without_using_private_fields():
    roles = (SearchRole("Python Developer"), SearchRole("Payroll Analyst"))
    planned = plan_search(roles, current_location="Chandigarh, India", preferred="Mohali, Pune",
                          work_mode="", early_career=True, skills=("a@example.com", "FastAPI"))
    assert any(item.location == "Mohali" and item.keywords == "Junior Python Developer" for item in planned)
    assert any(item.remote and item.country == "india" and item.keywords == "Payroll Analyst" for item in planned)
    assert all("@" not in item.keywords and item.location != "Chandigarh" for item in planned)
    experienced = plan_search((SearchRole("Payroll Analyst"),), current_location="Toronto, Canada", preferred="",
                              work_mode="remote", early_career=False)
    assert all(item.remote and item.country == "canada" and "Junior" not in item.keywords for item in experienced)
    assert country_for("SAS Nagar") == "india"
    assert locality_matches("Mohali", "Sahibzada Ajit Singh Nagar")
    assert metro_matches("Chandigarh", "Zirakpur")


def test_region_restrictions_and_domestic_onsite():
    def assess(location, mode, description="", preferred=""):
        return assess_location(advertised=location, work_mode=mode, description=description, preferred=preferred,
                               residence="Chandigarh, India", relocation="yes")
    assert not assess("SAS Nagar", "on-site", preferred="Mohali").gaps
    assert not assess("SAS Nagar", "on-site", preferred="India").gaps
    assert not assess("Bengaluru, India", "hybrid", preferred="India").gaps
    assert assess("Bengaluru, India", "hybrid", preferred="Mohali").incompatible
    assert assess("London, UK", "on-site", preferred="London").gaps
    assert not assess("London, UK", "on-site", preferred="London").incompatible
    assert not assess("Remote within India", "remote").gaps
    assert not assess("Worldwide remote", "remote", preferred="Mohali").gaps
    assert assess("Remote within US", "remote").incompatible
    assert assess("Worldwide remote", "remote", "Remote worldwide except India.").gaps


def test_dynamic_detail_links_robots_and_remote_normalization(monkeypatch):
    now = datetime.now(UTC)
    remote = {
        "guid": "https://himalayas.app/companies/example/jobs/python", "applicationLink":
            "https://himalayas.app/companies/example/jobs/python?utm_source=api", "companyName": "Remote Employer",
        "title": "Python Developer", "description": "<p>Build APIs with Python and FastAPI.</p>",
        "locationRestrictions": ["India"], "timezoneRestrictions": [], "expiryDate": int((now + timedelta(days=1)).timestamp()),
    }
    structured = {
        "@type": "JobPosting", "title": "Python Developer", "description": "Build Python APIs with FastAPI for an internal reporting tool.",
        "jobLocation": {"address": {"addressLocality": "Bengaluru", "addressCountry": "IN"}},
    }
    seen = []

    def route(request):
        seen.append((request.url.host, request.url.path))
        if request.url.host == "himalayas.app":
            if request.url.path == "/jobs/api/search":
                assert request.url.params["country"] == "india"
                return httpx.Response(200, json={"jobs": [remote]})
            return httpx.Response(200, json={"job": remote})
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /careers/private")
        if request.url.path == "/careers":
            return httpx.Response(200, text='<main><a href="/careers/python">Job</a><a href="/careers/private">Closed</a>'
                                  '<a href="https://private.invalid/careers/python">Bad</a></main>')
        return httpx.Response(200, text=f'<main>Maintain Python services and review API changes. '
                              f'<script type="application/ld+json">{json.dumps(structured)}</script></main>')

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        from app.integrations import hunt_sources
        site = next(site for site in hunt_sources.CAREER_SITES if "iapfsai" in site.host)
        monkeypatch.setattr(hunt_sources, "CAREER_SITES", (site,))
        monkeypatch.setattr(hunt_sources, "_remote_cache", {})
        sources = HuntSources(client, deadline=monotonic() + 10)
        tasks = plan_search((SearchRole("Python Developer"),), current_location="Bengaluru, India",
                            preferred="Bengaluru", work_mode="", early_career=False)
        reports = sources.search(tasks, lambda title: title == "python")
        assert reports[0][0].error == "source_unavailable"
        assert reports[0][1][0].location_text == "Bengaluru, India"
        assert sources.verify(reports[0][1][0]).availability == "verified_open"
        assert all(row.source_key == REMOTE for row in reports[-1][1])
        assert reports[-1][1][0].location_text == "Remote within India"
        assert sources.verify(reports[-1][1][0]).listing.apply_url == remote["applicationLink"]
        assert not any(path == "/careers/private" or host == "private.invalid" for host, path in seen)
        assert _remote_listing({**remote, "expiryDate": 1000}, now) is None


def test_filters_full_pool_then_replaces_unavailable_and_balances_employers(monkeypatch):
    board = next(board for board in BOARDS if board.site == "figma")
    now = datetime.now(UTC)

    def listing(id, employer, location, title):
        return Listing(source_key=board.key, external_job_id=str(id), company_name=employer, location_text=location,
                       job_title=title, source_work_mode="on-site", description="Build backend APIs with Python and FastAPI.",
                       source_url=f"https://job-boards.greenhouse.io/figma/jobs/{id}", retrieved_at=now)

    jobs = [listing(i, "Crowded", "London, UK", "Senior Python Developer") for i in range(1, 65)] + [
        listing(65, "One", "Mohali, India", "Junior Python Developer"),
        listing(66, "One", "Mohali, India", "Junior Python Developer"),
        listing(67, "Two", "Mohali, India", "Junior Python Developer"),
        listing(68, "Three", "Mohali, India", "Sr. Python Developer"),
    ]

    class Connector:
        def retrieve(self, _board):
            return SourceReport(source_key=board.key, company_name=board.company, retrieved=len(jobs),
                                malformed=0, truncated=False), jobs + [jobs[-2]]

    calls = []

    def verify(job):
        calls.append(job.external_job_id)
        return SourceCheck(availability="unavailable" if job.external_job_id == "65" else "verified_open",
                           listing=job, checked_at=now, evidence="fixture")

    candidate, master = uuid4(), uuid4()
    snapshot = CandidateSnapshot(candidate, master, 1, ())
    context = Context(1, (SearchRole("Python Developer"),))
    resume = "Alex Example\nLocation: Chandigarh, India\nProjects\nWeb API\nTechnologies: Python, FastAPI\n"
    result = run_hunt(snapshot, resume, context, HuntPreferences("Mohali"),
                      discover_jobs=lambda ctx: discover(lambda: ctx, (board,), Connector(), result_limit=None),
                      verify=verify, persist=lambda *_: uuid4())
    assert result["discovery"].duplicate_count == 1
    assert calls == ["65", "67", "66"]
    assert result["coverage"]["geographic_mismatch"] == 64
    assert result["coverage"]["eligibility_pending"] == 1
    assert [item["company"] for item in result["shortlist"]] == ["Two", "One"]
    assert len(result["available"]) == 2
