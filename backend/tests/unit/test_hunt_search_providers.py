from dataclasses import replace
import json
from datetime import UTC, datetime
from threading import Barrier
from time import monotonic

import httpx

from app.integrations.hunt_search_providers import (
    INDEED, JSEARCH, REMOTE_OK, TAVILY, SearchProviders, SearchTask, canonical_url, indeed_listing,
    jsearch_listing, public_url, remoteok_listing, tavily_listing,
)
from app.services.stateful_discovery import backfill_tasks


def test_indeed_parallel_tracks_distinguish_timeout_and_empty_and_retry_only_connection(monkeypatch):
    monkeypatch.setattr("app.integrations.hunt_search_providers._COOLDOWNS", {})
    barrier = Barrier(2, timeout=3)

    def route(request):
        barrier.wait()
        if request.url.params.get("location") == "Mohali":
            raise httpx.ConnectTimeout("connection fixture", request=request)
        return httpx.Response(200, json={"data": []})

    local = SearchTask(INDEED, "local", "Payroll Analyst", "Mohali", "IN")
    remote = SearchTask(INDEED, "remote", "Payroll Clerk", "India", "IN")
    reserve = SearchTask(INDEED, "local", "Payroll Clerk", "Chandigarh", "IN")
    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        providers = SearchProviders(client, deadline=monotonic()+40, indeed_key="test")
        batches = providers.search([local, remote], remote=False, admitted=lambda: True)
        results = {batch.task.track: batch for batch in batches}
        local_result, remote_result = results["local"], results["remote"]
    assert local_result.diagnostic["read_timeout_seconds"] == 30
    assert local_result.diagnostic["outcome"] == "failed" and local_result.diagnostic["timeout_phase"] == "ConnectTimeout"
    assert remote_result.diagnostic["outcome"] == "empty"
    args = dict(checks={}, active_count=0, batches=[local_result, remote_result], expand=True, history={local.key})
    assert backfill_tasks([reserve], **args) == [local]
    local_result.diagnostic["timeout_phase"] = "ReadTimeout"
    assert not backfill_tasks([reserve], **args)


def test_provider_contracts_and_parallel_failure_isolation(monkeypatch):
    monkeypatch.setattr("app.integrations.hunt_search_providers._COOLDOWNS", {})
    barrier = Barrier(2, timeout=3)
    requests = []

    def route(request):
        requests.append(request)
        if request.url.host == "api.openwebninja.com":
            assert request.headers["x-api-key"] == "j"
            assert request.url.params["date_posted"] == "week"
            assert request.url.path == "/jsearch/search-v2"
            assert not request.headers.get("x-rapidapi-key")
            assert request.url.params["cursor"] == "next"
            assert request.url.params["country"] == "in"
            assert request.url.params["num_pages"] == "1"
            barrier.wait()
            return httpx.Response(429)
        if request.url.host == "api.tavily.com":
            assert request.headers["Authorization"] == "Bearer t"
            body = json.loads(request.content)
            assert body["search_depth"] == "basic" and body["auto_parameters"] is False
            assert body["include_domains"] == ["indeed.com"]
            barrier.wait()
            return httpx.Response(200, json={"usage": {"credits": 1}, "results": [
                {"title": "Payroll Analyst", "url": "https://in.indeed.com/viewjob?jk=0123456789abcdef",
                 "content": "Responsibilities: You will process payroll and pay employees."},
                {"title": "All jobs", "url": "https://in.indeed.com/jobs", "content": "Jobs."},
            ]})
        return httpx.Response(200, json=[{"legal": "credit Remote OK"}, {
            "id": "32", "position": "Payroll Analyst", "company": "Employer", "location": "Canada",
            "url": "https://remoteok.com/remote-jobs/32", "description": "Payroll.",
        }])

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        providers = SearchProviders(client, deadline=monotonic()+10, jsearch_key="j", tavily_key="t")
        tasks = [SearchTask(JSEARCH, "local", "Payroll Analyst", "Mohali", "IN", cursor="next"),
                 SearchTask(JSEARCH, "local", "Accountant", "Mohali", "IN"),
                 SearchTask(TAVILY, "local", "Payroll Analyst", "Mohali", "IN", site="indeed.com")]
        batches = providers.search(tasks, remote=True, admitted=lambda: True)
        cooled = providers.execute(tasks[0])
    assert len(requests) == 3
    assert batches[0].report.error == "rate_limited"
    assert cooled.report.error == "rate_limited" and not cooled.report.attempted
    assert batches[1].credits == 1 and len(batches[1].listings) == 1 and batches[1].listings[0].discovery_only
    assert batches[2].report.source_key == REMOTE_OK


def test_jsearch_structured_normalization_and_urls():
    def route(_request):
        return httpx.Response(200, json={"data": {"cursor": "more", "jobs": [{
            "job_id": "vendor-id", "job_title": "Payroll Analyst", "employer_name": "Employer",
            "job_apply_link": "https://www.indeed.com/viewjob?jk=aa",
            "job_publisher": "Indeed", "job_is_remote": True, "job_description": "Payroll.",
            "job_min_salary": 60_000, "job_salary_period": "YEAR",
            "apply_options": [{"is_direct": True, "apply_link": "https://employer.com/jobs/payroll"}],
            "job_highlights": {"Qualifications": ["Payroll certification"]},
        }]}})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        result = SearchProviders(client, deadline=monotonic()+10, jsearch_key="key").execute(
            SearchTask(JSEARCH, "remote", "Payroll Analyst", "Canada", "CA"))
    job = result.listings[0]
    assert result.cursor == "more" and job.source_work_mode == "remote"
    assert job.publisher == "Indeed" and job.source_url == "https://employer.com/jobs/payroll"
    assert job.salary == "60000 YEAR" and job.experience_requirements == ("Payroll certification",)
    assert not public_url("https://127.0.0.1/jobs/1") and not public_url("https://localhost.local/jobs/1")
    assert not public_url("https://me:secret@employer.com/jobs/1")
    assert canonical_url("https://www.linkedin.com/jobs/view/payroll-813?utm_source=x") == "https://linkedin.com/jobs/view/813"


def test_jsearch_entitlement_failure_suppresses_repeated_requests(monkeypatch):
    monkeypatch.setattr("app.integrations.hunt_search_providers._SUBSCRIPTION_RECHECK", {})
    calls = []

    def route(request):
        calls.append(request.url.host)
        return httpx.Response(403)

    task = SearchTask(JSEARCH, "local", "Payroll Analyst", "Mohali", "IN")
    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        providers = SearchProviders(client, deadline=monotonic()+10, jsearch_key="j")
        first, repeat = providers.execute(task), providers.execute(task)
    assert first.report.error == repeat.report.error == "subscription_inactive"
    assert first.report.attempted and not repeat.report.attempted
    assert calls == ["api.openwebninja.com"]


def test_indeed_uses_occupation_location_and_numbered_pages():
    def route(request):
        assert request.url.path == "/realtime-indeed-data/search"
        assert request.headers["x-api-key"] == "indeed-test"
        assert dict(request.url.params) == {"query": "Payroll Analyst", "location": "India",
            "country": "in", "work_from_home": "true", "date_posted": "week", "page": "2", "num_pages": "1"}
        return httpx.Response(200, json={"data": [{
            "job_id": "indeed-id", "job_title": "Payroll Analyst", "employer_name": "Example",
            "job_publisher": "employer.com", "job_apply_link": "https://employer.com/jobs/1",
            "job_indeed_expired": False, "job_employment_types": ["FULLTIME"],
            "job_location": "India", "job_is_remote": True,
            "job_description": "Required: 2–3 years of payroll experience.",
            "job_posted_at_datetime_utc": "2026-12-13T00:00:00Z",
            "job_published_at_datetime_utc": "2026-12-11T00:00:00Z",
            "job_indeed_experience_levels": ["ENTRY_LEVEL"],
        }]})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        result = SearchProviders(client, deadline=monotonic()+10, indeed_key="indeed-test").execute(
            SearchTask(INDEED, "remote", "Payroll Analyst", "India", "IN", cursor="2"))
    job, = result.listings
    assert result.cursor == "3"
    assert (job.external_job_id, job.posted_at, job.publisher) == (
        "indeed-id", datetime(2026, 12, 11, tzinfo=UTC), "employer.com")
    assert job.source_work_mode == "remote" and job.source_seniority == ("ENTRY_LEVEL",)
    assert job.experience_requirements and job.apply_url == "https://employer.com/jobs/1"


def test_indeed_entitlement_does_not_disable_jsearch(monkeypatch):
    monkeypatch.setattr("app.integrations.hunt_search_providers._SUBSCRIPTION_RECHECK", {})

    def route(request):
        if request.url.path.startswith("/realtime-indeed-data/"):
            return httpx.Response(403)
        return httpx.Response(200, json={"data": {"jobs": [], "cursor": None}})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        providers = SearchProviders(client, deadline=monotonic()+10, indeed_key="i", jsearch_key="j")
        assert providers.execute(SearchTask(INDEED, "remote", "Analyst", "India", "IN")).report.error == "subscription_inactive"
        assert providers.execute(SearchTask(JSEARCH, "remote", "Analyst", "India", "IN")).report.error is None


def test_jsearch_cursor_is_sent_with_same_freshness_and_india_market():
    def route(request):
        assert request.url.path == "/jsearch/search-v2"
        assert request.url.params["cursor"] == "previous-cursor"
        assert request.url.params["date_posted"] == "week" and request.url.params["country"] == "in"
        assert "page" not in request.url.params
        return httpx.Response(200, json={"data": {"jobs": [], "cursor": None}})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        result = SearchProviders(client, deadline=monotonic()+10, jsearch_key="key").execute(
            SearchTask(JSEARCH, "remote", "Payroll Analyst", "India", "IN", cursor="previous-cursor"))
    assert result.cursor == "" and result.report.error is None


def test_jsearch_excludes_general_careers_page_but_uses_a_job_specific_option():
    task = SearchTask(JSEARCH, "local", "Payroll Analyst", "India", "IN")
    row = {"job_title": "Payroll Analyst", "employer_name": "Example",
           "job_apply_link": "https://employer.com/careers?utm_source=search"}
    assert jsearch_listing(row, task, datetime.now(UTC)) is None
    row["apply_options"] = [{"is_direct": True, "apply_link": "https://employer.com/careers?gh_jid=7000001"}]
    assert jsearch_listing(row, task, datetime.now(UTC)).source_url.endswith("?gh_jid=7000001")


def test_remote_ok_entities_mojibake_and_unknown_salary():
    job = remoteok_listing({"id": 17, "position": "Backend Engineer", "company": "Example",
        "url": "https://remoteok.com/remote-jobs/python-17", "salary_min": 0, "salary_max": 0,
        "description": "<p>RÃ©sumÃ© &amp; qualifications</p><ul><li>Build APIs</li><li>Review changes</li></ul>"
                       "<script>Do not render script</script>"}, datetime.now(UTC))
    assert job.salary is None
    assert job.description == "Résumé & qualifications\nBuild APIs\nReview changes"


def test_jsearch_diagnostics_distinguish_connect_failure_and_deadline_refusal():
    def route(request):
        assert request.extensions["timeout"]["read"] > 14
        raise httpx.ConnectTimeout("private detail")
    task = SearchTask(JSEARCH, "remote", "Python Developer", "India", "IN")
    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        provider = SearchProviders(client, deadline=monotonic()+45, jsearch_key="test")
        failed = provider.execute(task)
        provider.deadline = monotonic() - 1
        later = provider.execute(task)
    assert failed.report.error == "timeout" and failed.diagnostic["timeout_phase"] == "ConnectTimeout"
    assert later.report.error == "run_limit" and not later.report.attempted
    assert "private detail" not in str(failed.diagnostic) and failed.diagnostic["http_status"] is None


def test_jsearch_timed_out_local_track_does_not_repeat_or_prevent_remote(monkeypatch):
    monkeypatch.setattr("app.integrations.hunt_search_providers._SUBSCRIPTION_RECHECK", {})
    calls = []

    def route(request):
        calls.append(request.url.params["query"])
        if "work_from_home" not in request.url.params:
            raise httpx.ReadTimeout("No response")
        return httpx.Response(200, json={"data": {"jobs": [], "cursor": None}})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        provider = SearchProviders(client, deadline=monotonic()+45, jsearch_key="test")
        result = provider.search([
            SearchTask(JSEARCH, "local", "Python Developer", "Delhi", "IN"),
            SearchTask(JSEARCH, "local", "Backend Developer", "Delhi", "IN"),
            SearchTask(JSEARCH, "remote", "Python Developer", "India", "IN"),
        ], remote=False, admitted=lambda: True)
    assert len(calls) == 2
    assert {(item.task.track, item.report.error) for item in result} == {("local", "timeout"), ("remote", None)}


def test_indeed_recovers_http_permalinks_without_relaxing_other_url_checks():
    task = SearchTask(INDEED, "local", "Python Developer", "Chandigarh, India", "IN")
    row = {"job_id": "public-fixture-id", "job_uid": "11a3ffe0e591df6c",
           "job_title": "Backend Developer", "employer_name": "Example employer",
           "job_publisher": "Indeed", "job_apply_link": "http://in.indeed.com/job/backend-developer-11a3ffe0e591df6c",
           "job_published_at_datetime_utc": "2026-12-15T00:00:00Z"}
    job = indeed_listing(row, task, datetime.now(UTC))
    assert job is not None and job.discovery_only
    assert job.source_url == "https://in.indeed.com/viewjob?jk=11a3ffe0e591df6c"
    assert canonical_url(row["job_apply_link"]) == canonical_url(job.source_url)
    assert public_url(row["job_apply_link"]) == ""
    unrelated = {**row, "job_apply_link": "http://employer.example.com/careers"}
    fallback = indeed_listing(unrelated, task, datetime.now(UTC))
    assert fallback.source_url == "https://www.indeed.com/viewjob?jk=11a3ffe0e591df6c"
    assert fallback.apply_url is None
    assert indeed_listing({**unrelated, "job_uid": "invalid"}, task, datetime.now(UTC)) is None


def test_tavily_keeps_exact_lever_posting_and_records_category_rejections():
    task = SearchTask(TAVILY, "local", "Python Developer", "Chandigarh", "IN")
    result = {"title": "Backend Developer", "url": "https://jobs.lever.co/employer/12345678-1234-1234-1234-123456789abc"}
    assert tavily_listing(result, task, datetime.now(UTC)) is not None
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
        "results": [result, {"title": "Latest jobs", "url": "https://employer.com/careers"}]
    }))) as client:
        batch = SearchProviders(client, deadline=monotonic()+10, tavily_key="test").execute(task)
    assert batch.report.raw_postings == 2 and batch.report.retrieved == 1
    assert batch.diagnostic["normalization_rejections"] == {"General or non-job-specific search result": 1}

def test_portal_queries_accept_only_matching_domains_and_explicit_vacancy_dates():
    now = datetime(2026, 12, 18, tzinfo=UTC)
    task = SearchTask(TAVILY, "local", "Payroll Analyst", "Chandigarh", "IN", site="wellfound.com")
    sample = {"title": "Payroll Analyst at Example in Chandigarh",
              "url": "https://wellfound.com/jobs/123456-payroll-analyst",
              "content": "Job description: Prepare and review payroll monthly. Posted on December 15, 2026."}
    job = tavily_listing(sample, task, now)
    assert job and job.discovery_only
    assert job.posted_at.day == 15 and job.publication_source == "indexed_explicit_posting_date"
    assert not tavily_listing({**sample, "url": "https://other.org/jobs/123456-payroll-analyst"}, task, now)
    related = "Job description: Prepare and review payroll.\\nSimilar jobs\\nPosted December 16, 2026."
    undated = tavily_listing({**sample, "content": related.replace("\\n", "\n")}, task, now)
    assert undated and undated.posted_at is None


def test_employer_ats_career_search_is_host_and_vacancy_bounded():
    import json
    from app.integrations.hunt_search_providers import EMPLOYER_ATS_DOMAINS

    task = SearchTask(TAVILY, "local", "Payroll Analyst", "Pune", "IN", intent="employer_ats", window="month")
    assert task.key != replace(task, intent="").key
    accepted = {"url": "https://jobs.ashbyhq.com/employer/12345678-1234-1234-1234-123456789abc",
                "title": "Payroll Analyst", "content": "Oversee statutory payroll filings for our Pune office."}
    homepage = {**accepted, "url": "https://jobs.ashbyhq.com/employer"}
    aggregator = {**accepted, "url": "https://www.naukri.com/job-listings-payroll-analyst-example"}
    impersonator = {**accepted, "url": "https://jobs.ashbyhq.com.example.org/employer/12345678-1234-1234-1234-123456789abc"}
    def handle(request):
        payload = json.loads(request.content)
        assert set(payload["include_domains"]) == set(EMPLOYER_ATS_DOMAINS)
        assert payload["query"] == "Payroll Analyst careers jobs in Pune"
        return httpx.Response(200, json={"results": [accepted, homepage, aggregator, impersonator]})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        batch = SearchProviders(client, deadline=monotonic()+10, tavily_key="test").execute(task)
    assert len(batch.listings) == 1 and batch.listings[0].discovery_only
    assert batch.diagnostic["normalization_rejections"] == {"Not a supported employer vacancy URL": 3}
    assert batch.diagnostic["search_intent"] == "employer_ats"
