from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.agents.job_validation import Inputs, SavedListing, ValidationStale, validate_jobs
from app.agents.role_context import CandidateSnapshot, EligibleFact
from app.integrations.job_boards import Listing
from app.integrations.job_verification import PublicPostingVerifier, SourceCheck
from app.services.job_requirement_preview import assess, extract_requirements, risk_warnings

GH_URL = "https://careers.datadoghq.com/detail/123/"
SMART_URL = "https://jobs.smartrecruiters.com/BoschGroup/123-payroll"


def check(handler, url=GH_URL, board="greenhouse:global:datadog"):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return PublicPostingVerifier(client, deadline=float("inf")).check(board, url)


def greenhouse(**extra):
    return {"id": 123, "internal_job_id": 234, "title": "Payroll Analyst", "content": "Python is required.",
            "absolute_url": GH_URL, **extra}


def test_published_identity_and_explicit_closure_only():
    def published(request):
        assert request.method == "GET" and request.url.host == "boards-api.greenhouse.io"
        assert request.url.path.endswith("/boards/datadog/jobs/123")
        return httpx.Response(200, json=greenhouse())
    assert check(published).availability == "verified_open"
    expired = check(lambda _: httpx.Response(200, json=greenhouse(application_deadline="2000-01-01T00:00:00Z")))
    assert expired.availability == "unavailable" and "deadline" in expired.evidence
    assert check(lambda _: httpx.Response(200, json=greenhouse(id=321))).identity_issue
    inactive = check(lambda _: httpx.Response(200, json={
        "id": "123", "active": False, "company": {"identifier": "BoschGroup"},
    }), SMART_URL, "smartrecruiters:global:boschgroup")
    assert inactive.availability == "unavailable"
    inconsistent = check(lambda _: httpx.Response(200, json={
        "id": "123", "active": False, "company": {"identifier": "Other"},
    }), SMART_URL, "smartrecruiters:global:boschgroup")
    assert inconsistent.availability == "uncertain"


def test_ambiguous_cdn_path_is_never_requested():
    def unexpected(_):
        pytest.fail("An untrusted posting URL must not lead to a request")
    assert check(unexpected, "https://careers.datadoghq.com@external.example/detail/123/").identity_issue
    assert check(unexpected, "https://www.mongodb.com/careers/job/?gh_jid=../bad",
                 "greenhouse:global:mongodb").identity_issue


def test_public_posting_with_unexpected_application_link_returns_warning_signal():
    posting_id = "b5bd0a4f-0459-476a-98e0-6698d8caf697"
    hosted = f"https://jobs.lever.co/spotify/{posting_id}"

    def published(request):
        assert request.url.host == "api.lever.co"
        return httpx.Response(200, json={
            "id": posting_id, "text": "Payroll Analyst", "descriptionPlain": "Python is required.",
            "hostedUrl": hosted, "applyUrl": "https://other.example/submit",
        })

    result = check(published, hosted, "lever:global:spotify")
    assert result.availability == "verified_open" and result.destination_issue
    assert result.listing.apply_url is None


@pytest.mark.parametrize("code", [404, 410, 429, 503])
def test_http_errors_preserve_uncertainty(code, monkeypatch):
    from app.integrations import job_boards
    monkeypatch.setattr(job_boards, "_retry_after", {})
    assert check(lambda _: httpx.Response(code)).availability == "uncertain"


def test_ashby_absence_unlisted_and_truncated_coverage_do_not_prove_expiry():
    result = check(lambda _: httpx.Response(200, json={"jobs": []}),
                   "https://jobs.ashbyhq.com/notion/939da8ac-3f55-4e23-8b13-ed4867a8f4e0", "ashby:global:notion")
    assert result.availability == "uncertain"


def test_risk_requires_positive_payment_or_sensitive_data_request():
    assert risk_warnings("We will not ask you to pay an application fee. Never send gift cards.") == []
    assert risk_warnings("Please report recruiters who ask you to send gift cards.") == []
    warnings = risk_warnings("Pay an application fee. Send us gift cards. Send your social security number.")
    assert len(warnings) == 3
    assert warnings[0].evidence.casefold() == "pay an application fee"


def test_mandatory_preferred_missing_seniority_and_location():
    source = ("Python is required. SQL is preferred. Minimum 5 years of professional experience required. "
              "Remote USA only. You must be authorized to work in the US. No experience is required.")
    requirements = extract_requirements(source)
    assert [(r.kind, r.mandatory) for r in requirements] == [
        ("skill", True), ("skill", False), ("experience", True), ("geography", True), ("authorization", True)
    ]
    assert all(r.evidence in source for r in requirements)
    python = EligibleFact(uuid4(), "technical_skill", '"Python"')
    project = EligibleFact(uuid4(), "project", '"10 years of total professional experience"')
    fresher = EligibleFact(uuid4(), "employment_experience", '"0 years of total professional experience"')
    senior = EligibleFact(uuid4(), "employment_experience", '{"summary":"7 years of total professional experience"}')
    assert assess(requirements[0], (python,)).satisfied is True
    assert assess(requirements[1], (python,)).satisfied is None
    assert assess(requirements[2], (project,)).satisfied is None
    assert assess(requirements[2], (fresher,)).satisfied is False
    assert assess(requirements[2], (senior,)).satisfied is True
    assert assess(requirements[3], (senior,)).satisfied is None
    assert assess(requirements[4], (senior,)).satisfied is None
    assert extract_requirements("Senior Python Developer") == []
    assert extract_requirements("We have 20+ years of professional experience.") == []
    restricted, = extract_requirements("No sponsorship is available.")
    assert restricted.kind == "authorization" and restricted.mandatory
    assert assess(restricted, ()).satisfied is None


def inputs():
    candidate = CandidateSnapshot(uuid4(), uuid4(), 1, ())
    job = SavedListing(
        job_id=uuid4(), job_title="Payroll Analyst", company_name="Datadog", source_key="greenhouse:global:datadog",
        source_url=GH_URL, apply_url=None, description="Python is required.", location_text=None,
        source_work_mode=None, source_employment_type=None, posted_at=None, source_updated_at=None,
        retrieved_at=datetime.now(UTC), listing_status="uncertain", source_status="uncertain", is_current=True,
    )
    return Inputs(candidate, (job,))


def test_graph_checks_changed_content_and_keeps_closure_source_scoped():
    state = inputs()
    class Verifier:
        def check(self, _source, _url, _posting_id):
            return SourceCheck(availability="unavailable", checked_at=datetime.now(UTC), evidence="Source closed")

    closed, = validate_jobs(lambda: state, Verifier())
    assert closed.source_availability == "unavailable" and closed.saved_availability == "uncertain"
    assert not closed.requirements

    job = state.jobs[0]
    class Changed:
        def check(self, _source, _url, _posting_id):
            return SourceCheck(availability="verified_open", checked_at=datetime.now(UTC), evidence="Published",
                               listing=Listing(source_key=job.source_key, external_job_id="123", company_name=job.company_name,
                                               job_title=job.job_title, description="SQL is preferred.", source_url=job.source_url,
                                               retrieved_at=datetime.now(UTC)))
    current, = validate_jobs(lambda: state, Changed())
    assert current.content_changed and current.requirements[0].requirement.description == "SQL"
    next_version = replace(state, profile=replace(state.profile, profile_version=2))
    newer_listing = replace(state, jobs=(job.model_copy(update={"description": "Changes while validating."}),))
    for changed in (next_version, newer_listing):
        versions = iter((state, changed))
        with pytest.raises(ValidationStale):
            validate_jobs(lambda: next(versions), Changed())
