from datetime import UTC, datetime
from types import SimpleNamespace

import httpx

from app.agents.job_discovery import Context, MAX_BOARDS, discover, select_boards
from app.integrations import job_boards
from app.integrations.job_boards import (
    BOARDS, Board, MAX_PAGES, PublicBoards, SMART_DETAIL_LIMIT, SMART_PAGE_SIZE, normalize,
)
from app.services.discovery_persistence import observation_payload, posting_identity

ASHBY = Board("ashby", "Example", "Example")
SMART = Board("smartrecruiters", "Example", "Example")
UUID_ID = "939da8ac-3f55-4e23-8b13-ed4867a8f4e0"
ASHBY_ROW = {
    "jobUrl": f"https://jobs.ashbyhq.com/example/{UUID_ID}",
    "applyUrl": f"https://jobs.ashbyhq.com/example/{UUID_ID}/application",
    "title": "Payroll Analyst", "isListed": True, "descriptionHtml": "<p>Process payroll.</p><script>discard()</script>",
    "secondaryLocations": [{"location": "Mumbai"}], "location": "Pune", "workplaceType": "Remote",
    "publishedAt": "2026-02-03T01:00:00Z",
}


def smart_row(posting_id="AbC123", title="Payroll Analyst"):
    url = f"https://jobs.smartrecruiters.com/Example/{posting_id}-payroll"
    return {
        "id": posting_id, "name": title, "company": {"identifier": "Example"}, "visibility": "PUBLIC",
        "location": {"fullLocation": "Pune, India", "hybrid": True, "remote": True},
        "postingUrl": url, "applyUrl": url + "?oga=true", "releasedDate": "2026-02-03T01:00:00Z",
        "jobAd": {"sections": {"jobDescription": {"text": "<p>Review payroll</p>"},
                               "qualifications": {"text": "Reporting experience"}}},
    }


def test_ashby_uuid_is_bound_to_public_board_url():
    item = normalize(ASHBY, ASHBY_ROW, datetime.now(UTC))
    assert item.external_job_id == UUID_ID and item.location_text == "Pune; Mumbai"
    assert item.description == "Process payroll."
    assert item.posted_at.isoformat().startswith("2026-02-03")
    assert observation_payload(ASHBY, item)["metadata"]["apply_url"].endswith("/application")
    for change in ({"id": "bad"}, {"isListed": False}, {"jobUrl": f"https://jobs.ashbyhq.com/wrong/{UUID_ID}"},
                   {"descriptionHtml": None}):
        assert normalize(ASHBY, {**ASHBY_ROW, **change}, datetime.now(UTC)) is None


def test_smart_uses_case_sensitive_posting_id_and_supplied_urls():
    item = normalize(SMART, smart_row(), datetime.now(UTC))
    assert item.description == "Review payroll\nQualifications:\nReporting experience"
    with_title = smart_row()
    with_title["jobAd"]["sections"]["qualifications"]["title"] = "Preferred Qualifications:"
    with_title["jobAd"]["sections"]["additionalInformation"] = {"text": "Health coverage"}
    assert normalize(SMART, with_title, datetime.now(UTC)).description == (
        "Review payroll\nPreferred Qualifications:\nReporting experience\nAdditional information:\nHealth coverage"
    )
    assert item.source_work_mode == "Hybrid" and item.apply_url.endswith("?oga=true")
    assert posting_identity(SMART, "AbC123") != posting_identity(SMART, "abc123")
    assert observation_payload(SMART, item)["metadata"]["source_url"] == item.source_url
    for change in ({"id": "../bad"}, {"postingUrl": "https://example.net"}, {"company": {"identifier": "Different"}},
                   {"visibility": "INTERNAL"}, {"jobAd": {}}):
        assert normalize(SMART, {**smart_row(), **change}, datetime.now(UTC)) is None
    unsafe = normalize(SMART, {**smart_row(), "applyUrl": "https://other.example/unsafe"}, datetime.now(UTC))
    assert unsafe.apply_url is None


def test_smart_paginates_then_caps_and_prioritizes_details_without_following_ref():
    list_offsets, details = [], []
    def respond(request):
        assert request.url.host == "api.smartrecruiters.com"
        if request.url.path.endswith("/postings"):
            offset = int(request.url.params["offset"])
            list_offsets.append(offset)
            rows = [smart_row(f"Ab{i}", "Payroll Analyst" if i >= 100 else "Other")
                    for i in range(offset, offset + SMART_PAGE_SIZE)]
            for row in rows:
                row["ref"] = "https://untrusted.invalid/"
            return httpx.Response(200, json={"content": rows, "totalFound": 999})
        posting_id = request.url.path.rsplit("/", 1)[1]
        details.append(posting_id)
        return httpx.Response(200, json=smart_row(posting_id))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        report, items = PublicBoards(client).for_titles(lambda title: title == "Payroll Analyst").retrieve(SMART)
    assert list_offsets == [0, 50, 100] and len(list_offsets) == MAX_PAGES
    assert details[:5] == ["Ab100", "Ab101", "Ab102", "Ab103", "Ab104"]
    assert len(details) == len(items) == SMART_DETAIL_LIMIT
    assert report.truncated and report.raw_postings == report.retrieved + report.records_limited


def test_multi_provider_timeout_and_response_limit_are_separate():
    def respond(request):
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(200, json={"jobs": [ASHBY_ROW, {**ASHBY_ROW, "isListed": False}]})
        raise httpx.ReadTimeout("test timeout")

    role = SimpleNamespace(role_title="Payroll Analyst", suggested_search_terms=())
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = discover(lambda: Context(1, (role,)), (ASHBY, SMART), PublicBoards(client))
        too_large, _ = PublicBoards(client).retrieve(Board("ashby", "Example", "Example", response_bytes=1))
    assert result.metrics.sources_failed == result.metrics.sources_succeeded == 1
    assert result.metrics.raw_postings == 2 and result.metrics.unlisted == 1
    assert len(result.jobs) == 1
    assert too_large.error == "response_limit"


def test_selection_is_bounded_diverse_and_rotates_the_full_registry():
    selection = select_boards(BOARDS, 0)
    assert len(selection) == MAX_BOARDS
    assert len({board.provider for board in selection}) == 4
    assert len(set(selection)) == len(selection)
    assert set(select_boards(BOARDS, 1)) != set(selection)
    reached = {board.key for rotation in range(len(BOARDS)) for board in select_boards(BOARDS, rotation)}
    assert reached == {board.key for board in BOARDS}


def test_public_retry_after_distinguishes_a_rate_limit_from_an_unattempted_source(monkeypatch):
    monkeypatch.setattr(job_boards, "_retry_after", {})
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "90"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = PublicBoards(client)
        first, _ = adapter.retrieve(ASHBY)
        second, _ = adapter.retrieve(ASHBY)
    assert first.attempted and not second.attempted
    assert first.error == second.error == "rate_limited"
    assert len(requests) == 1
