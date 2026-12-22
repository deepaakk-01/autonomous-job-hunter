import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from app.api.ai_admission import verified_route_resolver
from app.core.config import settings
from app.integrations.job_boards import BOARDS, SourceReport
from app.integrations.job_verification import SourceCheck
from app.llm.interface import ProviderRateLimitError
from app.main import app
from app.services import discovery_persistence, external_execution, job_search
from app.services.external_execution import BoundRoute, UsageReceipt
from app.services.postgres_execution import POLICY_VERSION
from .test_candidate_fact_review import _auth_client
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_discovery_persistence import BOARD, Connector, posting
from .test_job_matching_http import seed_match_facts
from .test_runtime_permissions import runtime_api


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_unsettled_job_analysis"], indirect=True)
def test_search_reuses_agents_admission_and_durable_intermediate_results(runtime_api, migrated_postgres_schema, monkeypatch):
    client, _, _, _ = runtime_api
    owner, _ = migrated_postgres_schema
    account, headers = _auth_client(client, f"search-{uuid4()}@example.com")
    _, outsider = _auth_client(client, f"outsider-{uuid4()}@example.com")
    candidate = UUID(account["candidate_profile"]["candidate_id"])
    for fact_id in seed_match_facts(owner, candidate):
        assert client.post(f"/api/v1/onboarding/facts/{fact_id}/review", headers=headers, json={"action":"confirm"}).status_code == 201

    jobs = [posting(value, description="Payroll is required.") for value in range(123, 127)]
    other_board = next(board for board in BOARDS if board.key != BOARD.key)
    checked = []
    dispatched = []
    entered, release = Event(), Event()
    mode = "first"
    probe = "normal"

    class Sources(Connector):
        def retrieve(self, board):
            if board == other_board:
                return SourceReport(source_key=board.key, company_name=board.company, retrieved=0,
                                    malformed=0, truncated=False, error="timeout"), []
            return super().retrieve(board)

    class Verifier:
        def __init__(self, *_args, **_kwargs):
            pass

        def check(self, source, url, posting_id):
            checked.append(posting_id)
            if probe == "wait" and not entered.is_set():
                entered.set()
                assert release.wait(12)
            if probe == "drift":
                with owner.begin() as db:
                    db.execute(text("UPDATE candidate_profile SET profile_version=profile_version+1 WHERE candidate_id=:id"),
                               {"id": candidate})
            current = next(item for item in jobs if item.external_job_id == posting_id)
            return SourceCheck(availability="verified_open", evidence="Synthetic public posting",
                               checked_at=datetime.now(UTC), listing=current)

    class Model:
        def __init__(self, purpose):
            self.purpose = purpose

        def invoke_structured(self, **arguments):
            dispatched.append(self.purpose)
            payload = json.loads(arguments["user_prompt"])
            if self.purpose == "role_inference":
                ref = next(record["fact_ref"] for record in payload["confirmed_facts"] if record["value"] == "Payroll")
                return {"roles": [{"role_title": "Payroll Analyst", "search_terms": ["Payroll Specialist"],
                                  "confidence": 0.9, "reasoning": "Confirmed payroll skill.",
                                  "evidence": [{"fact_ref": ref, "explanation": "The role uses the confirmed payroll skill."}]}]}
            assert "confirmed_facts" not in payload
            if mode == "provider_failure":
                raise ProviderRateLimitError("synthetic rate limit", retry_after_seconds=90)
            if dispatched.count(self.purpose) == 2:
                return {"complete": False, "requirements": []}
            return {"complete": True, "requirements": [
                {"kind": "skill", "relation": "single", "evidence_id": 0, "items": ["Payroll"]},
            ]}

    def resolver():
        return lambda scope, _: BoundRoute("USD", Decimal("0.01"), Model(scope.operation),
                                          lambda: UsageReceipt("fixture", "verified", 31, 9, Decimal("0")))

    monkeypatch.setattr(discovery_persistence, "BOARDS", (BOARD, other_board))
    monkeypatch.setattr(job_search, "PublicBoards", lambda *_args, **_kwargs: Sources(jobs))
    monkeypatch.setattr(job_search, "PublicPostingVerifier", Verifier)
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    monkeypatch.setattr(settings, "llm_max_retries", 0)
    monkeypatch.setattr(external_execution, "_JOB_ANALYSIS_COOLDOWNS", {})
    monkeypatch.setitem(app.dependency_overrides, verified_route_resolver, resolver)
    base = "/api/v1/jobs/search"
    ai = "/api/v1/ai/settings"

    def search(authorized, auth=headers):
        response = client.post(base, headers=auth, json={"external_processing_authorized": authorized})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    assert client.post(base, json={"external_processing_authorized": False}).status_code == 401
    assert client.get(base + "/readiness", headers=outsider).json()["profile_ready"] is False
    assert client.get(base + "/readiness", headers=headers).json()["current_roles"] == 0
    assert search(False)["stages"][-1]["codes"] == ["external_processing_not_authorized"]
    assert search(True, outsider)["stages"][0]["codes"] == ["current_master_required"]
    assert client.put(ai + "/privacy", headers=headers, json={
        "allow_profile_processing": True, "allow_document_storage": False, "retention_days": 90,
    }).status_code == 200
    assert search(True)["stages"][-1]["codes"] == ["recorded_consent_required"]
    assert client.put(ai + "/consent/role_inference", headers=headers,
                      json={"version": POLICY_VERSION, "accepted": True}).status_code == 200
    assert search(True)["stages"][-1]["codes"] == ["budget_configuration_required"]
    assert not dispatched
    assert client.put(ai + "/budget", headers=headers, json={"cap": "0.50"}).status_code == 200
    assert client.put(ai + "/consent/job_requirement_analysis", headers=headers,
                      json={"version": POLICY_VERSION, "accepted": True}).status_code == 200

    outcome = search(True)
    assert outcome["outcome"] == "partial", outcome
    assert outcome["source_coverage"]["sources_failed"] == 1
    assert outcome["source_coverage"]["sources_succeeded"] == 1
    assert outcome["discovered"] == outcome["selected"] == outcome["source_checks"] == 4
    assert outcome["completed_analyses"] == outcome["incomplete_analyses"] == outcome["scored"] == 1
    assert outcome["unscored"] == 3 and outcome["analysis_slots_used"] == 2
    skipped = [row["analysis"] for row in outcome["validations"] if row["analysis"]["status"] == "skipped"]
    assert [row["blockers"] for row in skipped] == [["search_analysis_limit"], ["search_analysis_limit"]]
    ranked, = outcome["ranked_opportunities"]
    assert ranked["eligibility_status"] == "eligible" and ranked["suitability"]["score"] == "100.00"
    assert dispatched == ["role_inference", "job_requirement_analysis", "job_requirement_analysis"]

    probe = "wait"
    with ThreadPoolExecutor(max_workers=1) as pool:
        active = pool.submit(search, False)
        try:
            assert entered.wait(10)
            concurrent = client.post(base, headers=headers, json={"external_processing_authorized": False})
            assert concurrent.status_code == 409 and concurrent.json()["detail"]["code"] == "job_search_busy"
        finally:
            release.set()
        duplicate_safe = active.result(timeout=16)
    assert duplicate_safe["source_coverage"] is None and duplicate_safe["reused_analyses"] == 1
    assert duplicate_safe["ranked_opportunities"][0]["match_id"] == ranked["match_id"]
    assert len(dispatched) == 3

    mode, probe = "provider_failure", "normal"
    failed = search(True)
    assert failed["failed_analyses"] == failed["analysis_slots_used"] == failed["reused_analyses"] == failed["scored"] == 1
    failed_analysis, = [row["analysis"] for row in failed["validations"] if row["analysis"]["status"] == "failed"]
    assert failed_analysis["provider_http_status"] == 429 and failed_analysis["retry_after_seconds"] == 90
    deferred = [row["analysis"] for row in failed["validations"] if row["analysis"]["status"] == "deferred"]
    assert len(deferred) == 2 and len(dispatched) == 4
    assert all(0 < row["retry_after_seconds"] <= 90 and row["provider_http_status"] is None for row in deferred)
    analysis_stage = next(stage for stage in failed["stages"] if stage["name"] == "requirements_analysis")
    assert {"provider_rate_limited", "provider_cooldown_active", "usage_receipt_unavailable"} <= set(analysis_stage["codes"])
    before = len(dispatched)
    probe = "drift"
    assert search(True)["outcome"] == "interrupted"
    assert len(dispatched) == before
    assert client.get("/api/v1/jobs/matches?view=history", headers=outsider).json()["total"] == 0
    with owner.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM job_match")) == 1
        assert db.scalar(text("SELECT count(*) FROM job_analysis")) == 1
        assert db.scalar(text("SELECT count(*) FROM job_listing_snapshot")) == 4
        assert db.scalar(text("SELECT count(*) FROM workflow_run WHERE workflow_type='job_discovery'")) == 1
        assert db.scalar(text("SELECT count(*) FROM workflow_run WHERE error_code='unsettled_execution'")) == 1
