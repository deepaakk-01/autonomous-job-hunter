from datetime import UTC, datetime, timedelta
from time import monotonic

import httpx
import pytest

from app.integrations.application_availability import ApplicationVerifier
from app.integrations.hunt_sources import CAREER_SITES, HuntSources
from app.services.hunt_freshness import freshness
from app.services.hunt_search_plan import SearchQuery


DIRECTORY = """
<div class="openings-box">
  <div class="job-title">Payroll Specialist</div>
  <div class="job-details">Mumbai</div>
  <div class="job-type">Full Time</div>
  <a href="/career/payroll-specialist?location=Mumbai">Apply Now</a>
</div>
"""
DETAIL = """
<h1>Payroll Specialist</h1>
<div class="job-openings-left"><p>Review payroll changes and reconcile recurring payment registers.
Work with the finance and HR teams to document exceptions each month.</p></div>
<form action="https://suryahospitals.com/careerpost" method="post">
<input type="hidden" name="job_title" value="Payroll Specialist">
<input type="hidden" name="city" value="Mumbai">
<input type="email" name="email"><input type="file" name="file"><button type="submit">Submit</button>
</form>
"""


@pytest.mark.parametrize("bound_city", ["Mumbai", "Pune"])
def test_reviewed_index_requires_same_job_and_city_in_application_form(bound_city):
    site = next(s for s in CAREER_SITES if s.directory)
    seen = []

    def transport(request):
        assert request.method == "GET"
        seen.append((request.url.host, request.url.path))
        if request.url.host != site.host:
            raise AssertionError("An unrelated source should not be read")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path == site.root:
            return httpx.Response(200, text=DIRECTORY)
        assert request.url.params.get("location") == "Mumbai"
        return httpx.Response(200, text=DETAIL.replace('name="city" value="Mumbai"', f'name="city" value="{bound_city}"'))

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        source = HuntSources(client, deadline=monotonic() + 20)
        reports = source.search((SearchQuery("Payroll Specialist", "Mumbai, India", "india", False, "", ""),),
                                lambda title: title == "Payroll Specialist")
        _, (job,) = reports[0]
        check = ApplicationVerifier(client, deadline=monotonic() + 20).check(job)
    assert job.location_text == "Mumbai, India"
    assert job.posted_at is None
    assert check.application_status == ("open" if bound_city == "Mumbai" else "unverified")
    assert all(host == site.host for host, _ in seen)
    if bound_city == "Mumbai":
        now = datetime.now(UTC)
        evidence = {"application_status": "open", "listing": check.listing.model_dump(mode="json"),
                    "at": check.checked_at.isoformat(), "source": check.application_source}
        assert freshness(job, evidence, now) == (1, None)
        assert freshness(job, evidence, now + timedelta(minutes=16)) == (0, None)
        assert freshness(job, {**evidence, "source": "https://example.test/wrong"}, now) == (0, None)
