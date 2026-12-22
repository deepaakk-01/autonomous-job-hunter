from datetime import UTC, datetime
from time import monotonic

import httpx
import pytest

from app.integrations.application_availability import ApplicationVerifier
from app.integrations.job_boards import Listing
from app.integrations.workday_verification import parse_workday_posting, workday_posting

HOST = "https://northstar.wd5.myworkdayjobs.com"
DETAIL = HOST + "/Careers/job/Pune-India/Junior-Python-Developer_JR123"
DATA = {"jobPostingInfo": {"jobReqId": "JR123", "externalUrl": DETAIL,
                           "title": "Junior Python Developer", "location": "Pune, India",
                           "additionalLocations": ["Mumbai, India"], "canApply": True}}


def lead(**updates):
    return Listing(**{**dict(source_key="indexed", external_job_id="demo", company_name="Northstar",
                             job_title="Junior Python Developer", description="Build Python APIs.",
                             location_text="Pune, India", source_url=DETAIL,
                             retrieved_at=datetime.now(UTC), search_track="local", discovery_only=True), **updates})


@pytest.mark.parametrize("url", [
    "http://northstar.wd5.myworkdayjobs.com/Careers/job/Pune-India/Developer_JR123",
    "https://northstar.wd5.myworkdayjobs.com.evil.com/Careers/job/Pune-India/Developer_JR123",
    "https://northstar.wd5.myworkdayjobs.com@evil.com/Careers/job/Pune-India/Developer_JR123",
    HOST + "/Careers", HOST + "/Careers/job/../Developer_JR123",
    HOST + "/Careers/job/Pune-India/Developer_JR123%2fapply",
])
def test_rejects_arbitrary_hosts_and_nonvacancy_paths(url):
    assert parse_workday_posting(url) is None


def test_matches_locale_and_apply_variants_but_refuses_conflicting_postings():
    assert parse_workday_posting(DETAIL).key == parse_workday_posting(
        DETAIL.replace("/Careers", "/en-US/Careers") + "/apply/applyManually").key
    assert workday_posting(lead(alternate_apply_urls=(DETAIL.replace("JR123", "JR234"),))) is None


def verify(info=None, *, response_status=200, robots="User-agent: *\nAllow: /", track="local"):
    paths = []
    def handle(request):
        assert request.method == "GET"
        assert request.url.host == "northstar.wd5.myworkdayjobs.com"
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        assert request.url.path == "/wday/cxs/northstar/Careers/job/Pune-India/Junior-Python-Developer_JR123"
        if response_status == 302:
            return httpx.Response(302, headers={"Location": "https://evil.com/fake"})
        return httpx.Response(response_status, json={"jobPostingInfo": {**DATA["jobPostingInfo"], **(info or {})}})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        result = ApplicationVerifier(client, deadline=monotonic() + 5).check(lead(search_track=track))
    return result, paths


def test_exact_public_metadata_confirms_open_without_submitting():
    result, paths = verify()
    assert len(paths) == 2
    assert result.application_status == "open"
    assert result.listing.source_current_openings
    assert result.listing.location_text == "Pune, India; Mumbai, India"
    assert result.application_source == DETAIL


@pytest.mark.parametrize("info", [{"jobReqId": "JR999"}, {"externalUrl": DETAIL.replace("JR123", "JR999")},
                                 {"canApply": False}, {"location": ""}])
def test_ambiguous_and_newly_mismatched_metadata_remains_unconfirmed(info):
    assert verify(info)[0].application_status == "unverified"


def test_redirect_and_robots_are_not_bypassed_and_only_explicit_removal_is_closed():
    assert verify(response_status=302)[0].application_status == "unverified"
    assert verify(response_status=404)[0].application_status == "unverified"
    assert verify(response_status=410)[0].application_status == "closed"
    result, paths = verify(robots="User-agent: *\nDisallow: /wday/")
    assert result.application_status == "unverified" and paths == ["/robots.txt"]
    assert verify(track="remote")[1] == []
