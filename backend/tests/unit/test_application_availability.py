from datetime import UTC, datetime, timedelta
from time import monotonic
from types import SimpleNamespace

import httpx
from lxml.html import fromstring
import pytest

from app.integrations.application_availability import ApplicationVerifier, page_evidence
from app.integrations.hunt_search_providers import JSEARCH, TAVILY, SearchTask
from app.integrations.hunt_sources import REMOTE, public_identity
from app.integrations.job_boards import BOARDS, Listing
from app.integrations.job_verification import SourceCheck
from app.services.hunt_memory import application_status, availability_evidence, posting_identity
from app.services.stateful_discovery import backfill_tasks, provider_waves

POSTING_ID = "3ccc496f-aeda-471b-b23c-4b697ab2cdc9"
NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)
FORM = """<form><input name="email" type="email"><input name="resume" type="file">
<button type="submit">Send application</button></form>"""


def offer(**changes):
    board = next(board for board in BOARDS if board.provider == "lever")
    url = f"https://jobs.lever.co/{board.site}/{POSTING_ID}"
    job = Listing(source_key=board.key, external_job_id=POSTING_ID, source_url=url, apply_url=url + "/apply",
                  company_name=board.company, job_title="Payroll Analyst", description="Manage payroll.",
                  location_text="Mohali", retrieved_at=NOW)
    return job.model_copy(update=changes)


@pytest.mark.parametrize("content", [
    FORM,
    '<p>Email your resume to <a href="mailto:careers@example.com">careers@example.com</a> to apply.</p>',
])
def test_open_employer_form_or_email(content):
    assert page_evidence(fromstring(f"<article>{content}</article>"), "example.com", now=NOW)[0] == "open"


@pytest.mark.parametrize(("content", "expected"), [
    ("<p>Job description</p><button>Apply</button><p>Applications have closed.</p>", "closed"),
    ("<p>This job is no longer available.</p>" + FORM, "closed"),
    ("<p>Sign in to apply</p><button>Apply</button>", "unverified"),
    ('<p>Email your resume to <a href="mailto:careers@other.org">Apply</a></p>', "unverified"),
    ("<p>Apply by December 10, 2026</p>" + FORM, "expired"),
    ("<p>Open the job description</p><button>Apply</button>", "unverified"),
    ("<form><fieldset disabled><input name='email'><input name='resume'><button>Apply</button></fieldset></form>",
     "unverified"),
])
def test_description_button_and_deadline_require_real_application_evidence(content, expected):
    assert page_evidence(fromstring(f"<main>{content}</main>"), "example.com", now=NOW)[0] == expected


def test_expired_posting_is_classified_without_network():
    def unexpected(_):
        pytest.fail("Expired vacancy triggered a request")
    with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
        check = ApplicationVerifier(client, deadline=monotonic() + 5).check(
            offer(expires_at=datetime.now(UTC) - timedelta(days=1)))
    assert check.application_status == "expired" and not check.attempted


@pytest.mark.parametrize(("status", "body", "location", "expected"), [
    (200, "<main><p>No longer accepting applications</p></main>", "", "closed"),
    (503, "Service unavailable", "", "unverified"),
    (403, "Access denied", "", "unverified"),
    (302, "", "https://example.org/careers", "unverified"),
    (200, FORM.replace("<form>", "<form action='https://example.org/careers'>"), "", "unverified"),
    (200, f"<main>{FORM}</main>", "", "open"),
])
def test_indexed_ats_listing_uses_actual_apply_destination(status, body, location, expected, monkeypatch):
    listing = offer()
    indexed = listing.model_copy(update={"source_key": TAVILY, "external_job_id": "indexed", "apply_url": None})
    _, original = posting_identity(indexed)
    visited = []

    def respond(request):
        visited.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        assert request.method == "GET" and str(request.url) == listing.apply_url
        return httpx.Response(status, text=body, headers={"Location": location} if location else {})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        verifier = ApplicationVerifier(client, deadline=monotonic() + 5)
        monkeypatch.setattr(verifier.ats, "check", lambda *args, **kwargs: SourceCheck(
            availability="verified_open", listing=listing, checked_at=NOW, evidence="The source publishes this listing."))
        check = verifier.check(original)
    assert check.application_status == expected
    assert visited[-1] == listing.apply_url
    assert len(visited) == 2


def test_newer_explicit_closure_overrides_cached_open_and_survives_temporary_failures():
    listing = offer()
    row = {"listing": listing.model_dump(mode="json")}

    def checked(status, offset, result, latest=None):
        return SourceCheck(application_status=status, availability=result, evidence=status,
                           checked_at=NOW + timedelta(minutes=offset), listing=latest)

    earlier_open = checked("open", 0, "verified_open", listing)
    row["check"] = availability_evidence(row, earlier_open)
    assert application_status(row, NOW) == "open"
    assert application_status(row, NOW + timedelta(minutes=16)) == "unverified"
    row["check"] = availability_evidence(row, checked("closed", 1, "unavailable"))
    assert availability_evidence(row, earlier_open) is None
    assert availability_evidence(row, checked("unverified", 2, "uncertain")) is None
    assert application_status(row, NOW + timedelta(days=3)) == "closed"


def test_fresh_form_confirmation_expires_at_its_recorded_deadline():
    listing = offer()
    refreshed = offer(expires_at=NOW + timedelta(minutes=1))
    row = {"listing": listing.model_dump(mode="json")}
    row["check"] = availability_evidence(row, SourceCheck(application_status="open", availability="verified_open",
                                                       checked_at=NOW, listing=refreshed, evidence="Active form"))
    assert application_status(row, NOW + timedelta(minutes=2)) == "expired"
    assert application_status(row, NOW + timedelta(minutes=16)) == "expired"


def test_backfill_is_bounded_and_never_retries_a_blocked_provider():
    tasks = [SearchTask(provider, "local", "Payroll Analyst", "Mohali", "IN", cursor=str(page))
             for provider in (JSEARCH, TAVILY) for page in range(4)]
    first, reserve = provider_waves(tasks, jsearch_limit=3, tavily_limit=3)
    assert len(first) == 4 and len(reserve) == 2
    assert not set(first).intersection(reserve)
    checks = {"closed": {"application_status": "closed"}}
    exhausted = [SimpleNamespace(report=SimpleNamespace(source_key=JSEARCH, error="quota_exhausted"))]
    assert [task.provider for task in backfill_tasks(reserve, checks, active_count=49, batches=exhausted)] == [TAVILY]
    assert backfill_tasks(reserve, checks, active_count=50, batches=[]) == []
    assert backfill_tasks(reserve, {"uncertain": {"application_status": "unverified"}}, active_count=0, batches=[]) == []
    page = SimpleNamespace(report=SimpleNamespace(source_key=JSEARCH, error=None), task=first[0], cursor="next")
    selected = backfill_tasks(reserve, checks, active_count=49, batches=[page])
    assert selected[0].cursor == "next"
    assert backfill_tasks(reserve, checks, active_count=49, batches=[page], history={selected[0].key}) == reserve
    wider = backfill_tasks(reserve, {}, active_count=0, batches=[], expand=True)
    assert len(wider) == len(reserve) and all(task.window == "month" and not task.cursor for task in wider)


@pytest.mark.parametrize(("status", "expected"), [(200, "open"), (410, "closed"), (503, "unverified")])
def test_himalayas_checks_documented_open_status_without_scraping_or_replacing_link(status, expected):
    now = datetime.now(UTC)
    url = "https://himalayas.app/companies/example/jobs/payroll-analyst"
    apply = url + "?utm_source=api"

    def route(request):
        assert request.method == "GET"
        assert request.url.path == "/jobs/api/companies/example/jobs/payroll-analyst"
        return httpx.Response(status, json={"job": {
            "guid": url, "applicationLink": apply, "title": "Payroll Analyst", "companyName": "Example",
            "expiryDate": int((now + timedelta(days=2)).timestamp()), "pubDate": int(now.timestamp()),
            "locationRestrictions": ["India"], "timezoneRestrictions": [], "description": "Reconcile payroll.",
        }})

    job = offer(source_key=REMOTE, external_job_id=public_identity(url), source_url=url, apply_url=apply)
    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        check = ApplicationVerifier(client, deadline=monotonic()+5).check(job)
    assert check.application_status == expected
    if expected == "open":
        assert check.listing.apply_url == apply
        assert check.listing.posted_at is None and check.listing.source_updated_at is not None


def test_search_result_for_unregistered_employer_uses_only_the_exact_public_ats_job():
    listing_url = "https://job-boards.greenhouse.io/local-employer/jobs/123456"
    indexed = offer(source_key=TAVILY, source_url=listing_url, company_name="Local employer",
                    apply_url=listing_url, alternate_apply_urls=())
    visited = []

    def route(request):
        visited.append(str(request.url))
        assert request.method == "GET" and request.url.host == "boards-api.greenhouse.io"
        assert request.url.path == "/v1/boards/local-employer/jobs/123456"
        assert request.url.params["questions"] == "true"
        return httpx.Response(200, json={
            "id": 123456, "internal_job_id": 5678, "title": "Payroll Analyst",
            "absolute_url": listing_url, "content": "Prepare payroll.",
            "location": {"name": "Mohali"}, "first_published": datetime.now(UTC).isoformat(),
            "questions": [{"fields": [{"name": "email"}, {"name": "resume"}]}],
        })

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        verifier = ApplicationVerifier(client, deadline=monotonic()+5)
        result = verifier.check(indexed)
        bad = indexed.model_copy(update={"source_url": "https://job-boards.greenhouse.io.example.net/local-employer/jobs/123456"})
        assert verifier.check(bad).application_status == "unverified"
    assert result.application_status == "open"
    assert result.listing.posted_at is not None and len(visited) == 1


@pytest.mark.parametrize(("redirect", "expected", "visited_count"), [
    ("same", "open", 3), ("other", "unverified", 2), ("closed", "closed", 3),
])
def test_local_employer_form_redirect_must_keep_the_exact_ats_vacancy(redirect, expected, visited_count, monkeypatch):
    listing = offer(search_track="local")
    dynamic_url = f"https://jobs.lever.co/local-employer/{POSTING_ID}"
    listing = listing.model_copy(update={"source_url": dynamic_url, "apply_url": dynamic_url + "/apply",
                                         "source_key": "lever:global:local-employer"})
    indexed = listing.model_copy(update={"source_key": TAVILY, "external_job_id": "indexed", "apply_url": None})
    visited = []

    def respond(request):
        assert request.method == "GET"
        visited.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if str(request.url) == listing.apply_url:
            destination = dynamic_url if redirect != "other" else dynamic_url.replace(POSTING_ID, "12345678-1234-1234-1234-123456789abc")
            return httpx.Response(302, headers={"Location": destination})
        return httpx.Response(200, text="<main>Applications have closed.</main>" if redirect == "closed" else f"<main>{FORM}</main>")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        verifier = ApplicationVerifier(client, deadline=monotonic()+5)
        monkeypatch.setattr(verifier.ats, "check_board", lambda *a, **kw: SourceCheck(
            availability="verified_open", listing=listing, checked_at=NOW, evidence="Exact ATS vacancy."))
        result = verifier.check(indexed)
    assert result.application_status == expected
    assert result.listing.source_current_openings is (expected == "open")
    assert len(visited) == visited_count


def test_confirmed_undated_local_ats_form_is_visible_without_inventing_post_date():
    from app.services.hunt_freshness import freshness

    original = offer(source_key=TAVILY, posted_at=None, search_track="local")
    confirmed = offer(posted_at=None, source_current_openings=True)
    valid = {"application_status": "open", "at": NOW.isoformat(), "source": confirmed.apply_url,
             "listing": confirmed.model_dump(mode="json")}
    assert freshness(original, valid, NOW) == (1, None)
    assert freshness(original, {**valid, "application_status": "unverified"}, NOW) == (0, None)
    assert freshness(original, {**valid, "listing": {**valid["listing"], "source_current_openings": False}}, NOW) == (0, None)
    assert freshness(original.model_copy(update={"search_track": "remote"}), valid, NOW) == (0, None)
    assert freshness(original, valid, NOW + timedelta(minutes=16)) == (0, None)
    assert freshness(original, {**valid, "listing": {**valid["listing"],
        "posted_at": (NOW - timedelta(days=90)).isoformat()}}, NOW)[0] == 0
