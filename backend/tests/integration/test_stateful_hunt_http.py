"""Candidate-owned discovery and approval under the restricted PostgreSQL role."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from reportlab.pdfgen import canvas
from io import BytesIO

from app.integrations import hunt_search_providers
from app.integrations.job_boards import BOARDS, Listing, SourceReport
from app.integrations.job_verification import SourceCheck
from app.services import stateful_discovery
from app.core.config import settings
from app.services.postgres_execution import POLICY_VERSION
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_hunt_http import account, selection
from .test_runtime_permissions import runtime_api


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_prepared_applications"], indirect=True)
def test_stateful_tracks_cache_incremental_selection_and_removed_approval(runtime_api, monkeypatch):
    client, _, _, _ = runtime_api
    auth = account(client)
    stream = BytesIO()
    writer = canvas.Canvas(stream)
    text = writer.beginText(56, 760)
    for line in ("Avery Example", "Location: Chandigarh, India", "Skills", "Payroll, Excel and reconciliation.",
                 "Work Experience", "Payroll Analyst", "Reconciled payroll statements in Excel for business operations."):
        text.textLine(line)
    writer.drawText(text)
    writer.save()
    assert client.post("/api/v1/documents/resume", headers=auth, files={
        "file": ("resume.pdf", stream.getvalue(), "application/pdf"),
    }).status_code == 201
    assert client.put("/api/v1/ai/settings/privacy", headers=auth,
                      json={"allow_profile_processing": True, "allow_document_storage": True, "retention_days": 30}).status_code == 200
    assert client.put("/api/v1/ai/settings/consent/job_external_search", headers=auth, json={
        "version": POLICY_VERSION, "accepted": True,
    }).status_code == 200
    board = next(item for item in BOARDS if item.site == "figma")
    now = datetime.now(UTC)
    examined, provider_runs = [], []

    def job(identifier, location, mode, company="Figma"):
        return Listing(source_key=board.key, external_job_id=str(identifier), company_name=company,
                       job_title="Payroll Analyst", location_text=location, source_work_mode=mode,
                       source_url=f"https://job-boards.greenhouse.io/figma/jobs/{identifier}",
                       description="Reconcile payroll statements and prepare reports in Excel.",
                       retrieved_at=now, posted_at=now)

    lead = Listing(source_key=hunt_search_providers.TAVILY, external_job_id="pending", job_title="Payroll Analyst",
                   company_name="", location_text="Worldwide remote", source_work_mode="remote",
                   search_track="remote", source_url="https://unknown-employer.com/jobs/payroll-analyst",
                   description="Responsibilities: You will reconcile payroll records.", discovery_only=True, retrieved_at=now,
                   posted_at=now)
    old_indeed = lead.model_copy(update={"source_key": hunt_search_providers.INDEED, "external_job_id": "old-indeed",
        "publisher": "Indeed", "company_name": "Other employer", "source_url": "https://indeed.com/viewjob?jk=9f90fe82cc917962",
        "posted_at": now - timedelta(days=365), "source_expired": False,
    })
    recent_indeed = lead.model_copy(update={"source_key": hunt_search_providers.INDEED, "external_job_id": "recent-indeed",
                                          "publisher": "Employer career page", "company_name": "Indexed employer"})
    postings = [job(710010, "Mohali", "on-site"), job(710011, "Bengaluru", "on-site"),
                job(710012, "Worldwide remote", "remote"), job(710013, "Remote within United States", "remote"),
                job(710014, "Worldwide remote", "remote")]

    class Connector:
        def __init__(self, *_args, **_kwargs):
            pass

        def retrieve(self, selected):
            examined.append(selected.key)
            return SourceReport(source_key=selected.key, company_name=selected.company, retrieved=len(postings),
                                malformed=0, truncated=False, raw_postings=len(postings)), postings

    def sources(self, tasks, *, remote, admitted):
        assert admitted()
        provider_runs.append({item.track for item in tasks})
        if not remote:
            return []
        task = next(item for item in tasks if item.provider == hunt_search_providers.TAVILY and item.track == "remote")
        indeed_task = next(item for item in tasks if item.provider == hunt_search_providers.INDEED and item.track == "remote")
        return [self._batch(hunt_search_providers.TAVILY, [lead], 1, task=task, credits=1),
                self._batch(hunt_search_providers.INDEED, [old_indeed, recent_indeed], 2, task=indeed_task)]

    def verify(self, listing):
        if listing.discovery_only:
            return SourceCheck(availability="uncertain", application_status="unverified",
                               evidence="Unverified fixture", checked_at=now, attempted=False)
        result = next(post for post in postings if post.external_job_id == listing.external_job_id)
        return SourceCheck(availability="verified_open", application_status="open", evidence="Public fixture",
                           application_source=result.source_url, checked_at=now, listing=result)

    monkeypatch.setattr(stateful_discovery, "BOARDS", (board,))
    monkeypatch.setattr(stateful_discovery, "PublicBoards", Connector)
    monkeypatch.setattr(stateful_discovery.HuntSources, "search", lambda *_: [])
    monkeypatch.setattr(stateful_discovery.SearchProviders, "search", sources)
    monkeypatch.setattr(stateful_discovery.ApplicationVerifier, "check", verify)
    monkeypatch.setattr(settings, "hunt_automatic_limit", 2)
    monkeypatch.setattr(settings, "jsearch_pages_per_hunt", 2)
    monkeypatch.setattr(settings, "indeed_pages_per_hunt", 2)
    monkeypatch.setattr(settings, "tavily_requests_per_hunt", 2)

    def hunt(city, incremental=False):
        response = client.post("/api/v1/job-hunt/searches", headers=auth,
                               json={"location": city, "role": "Payroll Analyst", "incremental": incremental})
        assert response.status_code == 200, response.text
        return response.json()

    initial = hunt("Chandigarh, India")
    assert initial["summary"]["planning"] == "limited_fallback" and initial["summary"]["providers_searched"] == 3
    assert [item["location"] for item in initial["local"]] == ["Mohali"]
    assert len(initial["remote"]) == 2 and len(initial["unverified_remote"]) == 1
    assert initial["summary"]["packages_prepared"] == 2
    assert initial["summary"]["verified"] == 3 and initial["summary"]["verification_attempts"] == 3
    assert initial["summary"]["stale"] == 1 and initial["summary"]["active_remote"] == 2
    details = next(item for item in initial["summary"]["providers"] if item["company_name"] == "Indeed")
    assert details["status"] == "complete" and details["stale"] == 1 and details["normalized"] == 2
    assert initial["summary"]["duplicates"] == 1
    assert {item["origin"] for item in client.get("/api/v1/job-hunt/selection", headers=auth).json()} == {"automatic"}
    assert len(examined) == len(provider_runs) == 1
    again = hunt("Chandigarh, India")
    assert again["summary"]["cached"] and again["summary"]["new"] == 0
    assert again["summary"]["stale"] == 1
    assert again["summary"]["packages_prepared"] == 0 and len(examined) == len(provider_runs) == 1
    manual = next(card for card in again["remote"] if not card["selected"] and "greenhouse.io" in card["url"])
    manual_url = "/api/v1/job-hunt/selection/" + manual["key"]
    first_selection = client.post(manual_url, headers=auth).json()
    assert first_selection["origin"] == "manual" and first_selection["status"] == "prepared"
    assert client.post(manual_url, headers=auth).json()["application_id"] == first_selection["application_id"]
    additional = hunt("Chandigarh, India", incremental=True)
    assert not additional["summary"]["cached"] and len(provider_runs) == 2
    assert additional["summary"]["new"] == 0
    assert additional["summary"]["verified"] == 3 and additional["summary"]["verification_attempts"] == 0
    assert additional["summary"]["packages_prepared"] == 0 and additional["summary"]["packages_reused"] == 3
    override = hunt("Bengaluru, India")
    assert [item["location"] for item in override["local"]] == ["Bengaluru"]
    assert {item["key"] for item in override["remote"]} == {item["key"] for item in initial["remote"]}
    assert provider_runs[-1] == {"local"}
    assert override["summary"]["packages_prepared"] == 0
    assert client.get("/api/v1/job-hunt/profile", headers=auth).json()["location"] == "Chandigarh, India"

    unverified = next(card for card in override["unverified_remote"] if card["status"] == "unverified")
    url = "/api/v1/job-hunt/selection/" + unverified["key"]
    assert client.post(url, headers=auth).json() == {"origin": "manual", "application_id": None, "status": "pending"}
    assert client.post(url, headers=auth).status_code == 200
    queue = client.get("/api/v1/job-hunt/selection", headers=auth).json()
    assert sum(item["posting_key"] == unverified["key"] for item in queue) == 1
    assert client.delete(url, headers=auth).status_code == 200
    assert client.post(url, headers=account(client)).status_code in (404, 409)
    assert all(item["posting_key"] != unverified["key"] for item in client.get("/api/v1/job-hunt/selection", headers=auth).json())

    ready = client.get("/api/v1/applications", headers=auth).json()
    assert len(ready) == 3
    closed = ready[1]
    revision = closed["snapshot_id"]

    def no_longer_accepting(self, listing):
        return SourceCheck(availability="unavailable", application_status="closed",
                           application_source=listing.source_url, checked_at=datetime.now(UTC),
                           evidence="The employer application page explicitly reports closure.")

    monkeypatch.setattr(stateful_discovery.ApplicationVerifier, "check", no_longer_accepting)
    recheck_path = f"/api/v1/applications/{closed['application_id']}/availability"
    assert client.post(recheck_path, headers=account(client)).status_code == 404
    assert client.post(f"/api/v1/applications/{uuid4()}/availability", headers=auth).status_code == 404
    recheck = client.post(recheck_path, headers=auth)
    assert recheck.status_code == 200, recheck.text
    assert recheck.json()["application_availability"] == "closed"
    assert recheck.json()["snapshot_id"] == revision and recheck.json()["destination"] is None
    assert client.post("/api/v1/applications/approve", headers=auth, json={
        "confirmed": True, "packages": [selection(closed)],
    }).status_code == 409
    assert client.get(f"/api/v1/applications/{closed['application_id']}/files/resume.pdf",
                      params={"snapshot_id": revision}, headers=auth).status_code == 200
    active = hunt("Chandigarh, India")
    assert active["summary"]["closed"] == 1
    assert closed["listing_url"] not in {item["url"] for item in active["local"] + active["remote"]}

    queued = next(item for item in queue if item["application_id"] == ready[0]["application_id"])
    assert client.delete("/api/v1/job-hunt/selection/" + queued["posting_key"], headers=auth).status_code == 200
    assert client.post("/api/v1/applications/approve", headers=auth, json={
        "confirmed": True, "packages": [selection(ready[0])],
    }).status_code == 409
    assert len(client.get("/api/v1/applications", headers=auth).json()) == 2
    assert client.get("/api/v1/applications?collection=history", headers=auth).json()[0]["application_id"] == ready[0]["application_id"]
    assert hunt("Chandigarh, India")["summary"]["cached"]
