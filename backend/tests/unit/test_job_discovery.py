import asyncio
from hashlib import sha256
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.agents.discovery_terms import match_reason
from app.agents.job_discovery import Context, RolesRequired, StaleDiscovery, discover, plan_terms
from app.api.v1.endpoints import jobs
from app.integrations import job_boards
from app.integrations.job_boards import Board, PublicBoards, normalize
from app.services.discovery_persistence import posting_identity

GH = Board("greenhouse", "example", "Example")
LEVER = Board("lever", "example", "Example EU", "eu")
POSTING_ID = "8305f050-5afd-47c6-a545-69350a239140"
GH_ROW = {
    "id": 1, "internal_job_id": 2, "title": "Senior Payroll Analyst",
    "absolute_url": "https://job-boards.greenhouse.io/example/jobs/1",
    "content": "&lt;p&gt;Review payroll records.&lt;/p&gt;<script>discard me</script>",
    "updated_at": "2026-09-01T01:00:00Z",
}
LEVER_ROW = {
    "id": POSTING_ID, "text": "Payroll Analyst", "descriptionPlain": "Check payroll.",
    "categories": {"commitment": "Full Time", "location": "London"},
    "hostedUrl": f"https://jobs.eu.lever.co/example/{POSTING_ID}",
    "applyUrl": f"https://jobs.eu.lever.co/example/{POSTING_ID}/apply",
    "workplaceType": "hybrid",
}


def test_canonical_identity_uses_exact_posting_tuple_and_normalized_ids():
    value, key = posting_identity(GH, "0001")
    assert value == "1"
    assert key == "posting-v1:" + sha256(b'["greenhouse","global","example","1"]').hexdigest()
    assert posting_identity(GH, "2")[1] != key
    assert posting_identity(LEVER, POSTING_ID.upper()) == posting_identity(LEVER, POSTING_ID)


def test_greenhouse_normalization_does_not_infer_publication_or_render_html():
    result = normalize(GH, GH_ROW, datetime.now(UTC))
    assert result.description == "Review payroll records."
    assert result.source_updated_at is not None
    assert result.posted_at is None


def test_lever_regional_normalization_and_url_validation():
    result = normalize(LEVER, LEVER_ROW, datetime.now(UTC))
    assert result.source_work_mode == "hybrid"
    assert result.location_text == "London"
    assert result.apply_url.endswith("/apply")
    assert normalize(LEVER, {**LEVER_ROW, "applyUrl": "javascript:alert(1)"}, datetime.now(UTC)).apply_url is None


@pytest.mark.parametrize("change", [
    {"id": True}, {"content": None}, {"internal_job_id": None},
    {"absolute_url": "https://job-boards.greenhouse.io@untrusted.invalid/example/jobs/1"},
    {"absolute_url": "https://job-boards.greenhouse.io/other/jobs/1"},
    {"absolute_url": "https://job-boards.greenhouse.io/example/jobs/5"},
])
def test_malformed_or_untrusted_postings_are_excluded(change):
    assert normalize(GH, {**GH_ROW, **change}, datetime.now(UTC)) is None


@pytest.mark.parametrize(("reply", "error"), [
    (lambda _: httpx.Response(500), "source_unavailable"),
    (lambda _: httpx.Response(200, json={"unexpected": []}), "invalid_response"),
    (lambda _: httpx.Response(200, content=b"bad json"), "invalid_response"),
    (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=req)), "timeout"),
])
def test_source_errors_are_not_empty_success(reply, error):
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        report, items = PublicBoards(client).retrieve(GH)
    assert report.error == error
    assert items == []


def test_retry_after_blocks_follow_up_request(monkeypatch):
    monkeypatch.setattr(job_boards, "_retry_after", {})
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "180"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = PublicBoards(client)
        assert adapter.retrieve(LEVER)[0].error == "rate_limited"
        assert adapter.retrieve(LEVER)[0].error == "rate_limited"
    assert len(calls) == 1
    assert calls[0].url.host == "api.eu.lever.co"


def test_partial_discovery_dedup_and_profile_recheck():
    calls = []

    def respond(request):
        calls.append(request.url)
        if request.url.host.startswith("boards-api"):
            return httpx.Response(200, json={"jobs": [GH_ROW, GH_ROW, {}, {**GH_ROW, "id": 3}]})
        return httpx.Response(503)

    current = Context(3, (SimpleNamespace(role_title="Payroll Analyst", suggested_search_terms=("payroll analyst",)),))
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = PublicBoards(client)
        result = discover(lambda: current, (GH, LEVER), adapter)
        assert len(calls) == 2
        assert len(result.jobs) == result.duplicate_count == 1
        assert result.sources[0].malformed == 2
        assert result.sources[1].error == "source_unavailable"
        metrics = result.metrics
        assert (metrics.sources_attempted, metrics.sources_succeeded, metrics.sources_failed) == (2, 1, 1)
        assert metrics.raw_postings == metrics.valid_postings + metrics.malformed + metrics.records_limited == 4
        assert metrics.valid_postings == (
            metrics.relevance_excluded + result.duplicate_count + metrics.results_omitted_by_limit + metrics.results_returned
        )
        snapshots = iter((current, Context(4, current.roles)))
        with pytest.raises(StaleDiscovery):
            discover(lambda: next(snapshots), (GH,), adapter)
        with pytest.raises(RolesRequired):
            discover(lambda: None, (GH,), adapter)
    assert len(calls) == 3


def role(title, *terms):
    return SimpleNamespace(role_title=title, suggested_search_terms=terms)


@pytest.mark.parametrize(("roles", "title"), [
    ((role("Machine-Learning Engineer (Recommendation Systems)"),), "Senior ML Engineer"),
    ((role("AI/ML Engineer"),), "Machine Learning Engineer"),
    ((role("Payroll Specialist / Benefits Coordinator"),), "Employee Benefits Coordinator"),
    ((role("Human Resources Specialist", "People Operations Specialist"),), "People Ops Specialist"),
    ((role("Full-stack Developer", "SWE"),), "Full Stack Software Engineer"),
])
def test_equivalent_role_titles(roles, title):
    assert match_reason(title, "", plan_terms(roles))


def test_description_requires_supplied_specialty_and_occupation_in_title():
    terms = plan_terms((role("HR Compliance Specialist", "Python", "engineer", "manager"),))
    description = "You will serve as an HR compliance specialist for regional payroll teams."
    assert "description supports" in match_reason("Human Resources Specialist", description, terms)
    assert match_reason("Office Manager", description, terms) is None
    assert match_reason("Compliance Engineer", f"Python. {description}", terms) is None
    assert match_reason("HR Specialist", "General support and onboarding.", terms) is None


def test_customer_engineering_roles_are_not_treated_as_ai_engineering():
    title = "Senior Sales Engineer - AI Accounts"
    assert match_reason(title, "Work with AI engineers.", plan_terms((role("AI Engineer"),))) is None
    assert match_reason(title, "", plan_terms((role("Sales Engineer"),)))


def test_planning_gives_each_role_its_own_search_term_allowance():
    role_set = tuple(role(f"Domain{i} Analyst", *(f"Skill{i}_{j} Analyst" for j in range(7))) for i in range(12))
    plan = plan_terms(role_set)
    assert ("domain11", "analyst") in plan
    assert ("skill11", "5", "analyst") in plan
    assert ("skill11", "6", "analyst") not in plan
    assert plan_terms((role("ML Engineer", "Machine-Learning Engineer", "ml engineer"),)) == (("ml", "engineer"),)


def test_successful_board_can_return_a_genuine_zero_relevance_result():
    context = Context(1, (role("Civil Engineer"),))
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"jobs": [GH_ROW]}))) as client:
        result = discover(lambda: context, (GH,), PublicBoards(client))
    assert result.jobs == []
    assert result.metrics.relevance_excluded == result.metrics.valid_postings == 1
    assert result.metrics.sources_succeeded == 1


def test_http_requires_bearer_and_uses_only_authenticated_ids(monkeypatch):
    app = FastAPI()
    app.include_router(jobs.router, prefix="/api/v1")
    owner, candidate, other = uuid4(), uuid4(), uuid4()

    class RequestSession:
        def get_bind(self):
            return None

        def close(self):
            pass

    async def session():
        return RequestSession()

    async def identity():
        return SimpleNamespace(user=SimpleNamespace(user_id=owner),
                               candidate_profile=SimpleNamespace(candidate_id=candidate))

    calls = []

    def load(_engine, user_id, candidate_id, _connector):
        calls.append((user_id, candidate_id))
        raise RolesRequired

    monkeypatch.setattr(jobs, "run_discovery", load)
    app.dependency_overrides[jobs.get_db] = session

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = "/api/v1/jobs/discover"
            assert (await client.post(path)).status_code == 401
            app.dependency_overrides[jobs.require_authenticated_identity] = identity
            response = await client.post(path, json={"candidate_id": str(other)})
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "current_roles_required"

    # This in-process HTTP test only needs the selector loop. The Windows
    # Proactor can stall when AnyIO hands work to a thread under local IPC restrictions.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(asyncio.wait_for(exercise(), timeout=10))
    assert calls == [(owner, candidate)]


def test_related_ai_discovery_requires_technical_title_and_real_work():
    terms = plan_terms((role("AI Engineer"), role("Machine Learning Engineer"), role("Generative AI Engineer")))
    title = "Data Science Intern (Agentic AI & ML) - Dec 2026"
    duties = "Build LLM-driven workflows and autonomous agents. Use Python and SQL to analyze data."

    assert "normalized Career Roles" in match_reason("Remote Machine Learning Engineer", "", terms)
    assert "hands-on AI or ML work" in match_reason(title, duties, terms)
    assert match_reason(title, "Use AI tools to write reports and emails.", terms) is None
    assert match_reason(title, "", terms) is None
    assert match_reason("Digital Marketing Intern", duties, terms) is None
    assert match_reason("AI Sales Engineer", duties, terms) is None
    assert match_reason(title, duties, plan_terms((role("Payroll Analyst"),))) is None
