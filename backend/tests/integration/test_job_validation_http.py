from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.v1.endpoints import jobs as jobs_api
from app.api.ai_admission import verified_route_resolver
from app.core.config import settings
from app.integrations.job_verification import SourceCheck
from app.services import discovery_persistence
from app.services.external_execution import BoundRoute, UsageReceipt
from app.services.job_requirement_analysis import configuration
from app.services.job_validation_store import _analysis_lock
from app.services.postgres_execution import POLICY_VERSION
from .test_candidate_fact_review import _auth_client
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_discovery_persistence import BOARD, Connector, posting, seed_roles
from .test_runtime_permissions import runtime_api
from app.main import app


def test_validation_requires_current_ownership_and_creates_no_ai_execution(
    runtime_api, migrated_postgres_schema, monkeypatch: pytest.MonkeyPatch,
):
    client, _, engine, _ = runtime_api
    owner, _ = migrated_postgres_schema
    account, headers = _auth_client(client, f"validate-{uuid4()}@example.com")
    _, other_headers = _auth_client(client, f"other-{uuid4()}@example.com")
    candidate = UUID(account["candidate_profile"]["candidate_id"])
    seed_roles(owner, candidate)
    monkeypatch.setattr(discovery_persistence, "BOARDS", (BOARD,))
    run = discovery_persistence.run_discovery(engine, UUID(account["user_id"]), candidate, Connector([
        posting(description="Python is required."),
    ]))
    body = {"job_ids": [run["jobs"][0]["job_id"]]}
    url = "/api/v1/jobs/validate"
    checks = []

    class Verifier:
        def __init__(self, *_args, **_kwargs):
            pass

        def check(self, source, url, posting_id):
            checks.append((source, url, posting_id))
            return SourceCheck(availability="uncertain", checked_at=datetime.now(UTC), evidence="Temporary timeout")

    monkeypatch.setattr(jobs_api, "PublicPostingVerifier", Verifier)
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers=other_headers).status_code == 404
    assert client.post(url, json={"job_ids": body["job_ids"] * 2}, headers=headers).status_code == 422
    assert client.post(url, json={**body, "external_processing_authorized": True}, headers=headers).status_code == 422
    matching = "/api/v1/jobs/match"
    assert client.post(matching, json=body).status_code == 401
    assert client.post(matching, json=body, headers=other_headers).status_code == 404
    assert client.post(matching, json={"job_ids": body["job_ids"] * 2}, headers=headers).status_code == 422
    assert client.post(matching, json={**body, "candidate_id": str(candidate)}, headers=headers).status_code == 422
    comparison = client.post(matching, json=body, headers=headers)
    assert comparison.status_code == 200, comparison.text
    assert comparison.headers["Cache-Control"] == "no-store"
    item, = comparison.json()["jobs"]
    assert item["analysis_state"] == "missing" and item["comparison_state"] == "preliminary"
    assert item["mandatory_coverage"] == {"satisfied": 0, "unmet": 0, "unknown": 1}
    assert item["comparisons"][0]["candidate_evidence"] == []
    assert not checks
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    item, = response.json()["jobs"]
    assert item["source_availability"] == "uncertain"
    assert item["requirements"][0]["satisfied"] is None
    assert len(checks) == 1
    assert checks[0][2] == "123"
    with owner.connect() as connection:
        for name in ("budget_reservation", "model_usage_record", "agent_run"):
            assert connection.scalar(text(f"SELECT count(*) FROM {name}")) == 0
        assert connection.scalar(text("SELECT count(*) FROM job_listing_snapshot")) == 1

    class DuringChange(Verifier):
        def check(self, source, source_url, posting_id):
            with owner.begin() as connection:
                connection.execute(text("UPDATE job_source_listing SET listing_hash='newer-revision'"))
            return super().check(source, source_url, posting_id)

    monkeypatch.setattr(jobs_api, "PublicPostingVerifier", DuringChange)
    assert client.post(url, json=body, headers=headers).status_code == 409

    class DuringProfileChange(Verifier):
        def check(self, source, source_url, posting_id):
            with owner.begin() as connection:
                connection.execute(text("UPDATE candidate_profile SET profile_version=profile_version+1 WHERE candidate_id=:id"),
                                   {"id": candidate})
            return super().check(source, source_url, posting_id)

    monkeypatch.setattr(jobs_api, "PublicPostingVerifier", DuringProfileChange)
    assert client.post(url, json=body, headers=headers).status_code == 409


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_unsettled_job_analysis"], indirect=True)
def test_analysis_gate_public_reuse_history_and_snapshot_invalidation(runtime_api, migrated_postgres_schema, monkeypatch):
    client, _, engine, _ = runtime_api
    owner, _ = migrated_postgres_schema
    original = posting(description="Python or SQL is required.\nYou must live in Canada, excluding Quebec.")
    monkeypatch.setattr(discovery_persistence, "BOARDS", (BOARD,))

    def candidate_account():
        account, headers = _auth_client(client, f"analyze-{uuid4()}@example.com")
        candidate = UUID(account["candidate_profile"]["candidate_id"])
        seed_roles(owner, candidate)
        run = discovery_persistence.run_discovery(engine, UUID(account["user_id"]), candidate, Connector([original]))
        return account, headers, {"job_ids": [run["jobs"][0]["job_id"]]}

    account, headers, query = candidate_account()
    _, shared_headers, shared_query = candidate_account()
    assert query == shared_query
    _, outsider = _auth_client(client, f"outsider-{uuid4()}@example.com")
    calls = []
    probes = []
    newer = original
    outcome = "verified_open"
    older = False
    partial_model = False
    repair_model = False
    reopen = False
    ceiling = Decimal("0.10")
    billed_cost = None

    class Verifier:
        def __init__(self, *_args, **_kwargs):
            pass

        def check(self, source, url, posting_id):
            probes.append((source, url, posting_id))
            checked_at = datetime.now(UTC) - (timedelta(days=1) if older else timedelta())
            return SourceCheck(availability=outcome, checked_at=checked_at, evidence="Mocked public evidence", reopen=reopen,
                               listing=newer if outcome == "verified_open" else None)

    class Model:
        def invoke_structured(self, **arguments):
            calls.append(arguments["user_prompt"])
            if repair_model:
                prompt = json.loads(arguments["user_prompt"])
                skill = {"kind": "skill", "relation": "any_of", "evidence_id": 0,
                         "items": ["Python", "SQL" if "repair" in prompt else "Kubernetes"]}
                if "repair" in prompt:
                    assert [item["evidence_id"] for item in prompt["source_units"]] == [0]
                    assert "Kubernetes" not in calls[-1] and "Quebec" not in calls[-1]
                    return {"complete": True, "requirements": [skill]}
                return {"complete": True, "requirements": [skill, {
                    "kind": "geography", "relation": "single", "evidence_id": 1,
                    "items": ["Canada"],
                }]}
            if partial_model:
                return {"complete": True, "requirements": [
                    {"kind": "skill", "relation": "any_of", "evidence_id": 0, "items": ["Python", "SQL"]},
                    {"kind": "geography", "relation": "single", "evidence_id": 1, "items": ["Florida"]},
                ]}
            return {"complete": True, "requirements": [
                {"kind": "skill", "relation": "any_of", "evidence_id": 0, "items": ["Python", "SQL"]},
                {"kind": "geography", "relation": "single", "evidence_id": 1,
                 "items": ["Canada"]},
            ]}

    def resolve():
        return lambda *_: BoundRoute("USD", ceiling, Model(), lambda: UsageReceipt("test", "pinned", 100, 50, billed_cost))

    monkeypatch.setattr(jobs_api, "PublicPostingVerifier", Verifier)
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    monkeypatch.setattr(settings, "llm_max_retries", 0)
    monkeypatch.setitem(app.dependency_overrides, verified_route_resolver, resolve)
    path = "/api/v1/jobs/analyze"
    results = "/api/v1/jobs/validation-results"
    matching = "/api/v1/jobs/match"
    settings_path = "/api/v1/ai/settings"
    purpose = "job_requirement_analysis"

    def analyze(token=headers, authorized=True):
        response = client.post(path, headers=token, json={**query, "external_processing_authorized": authorized})
        assert response.status_code == 200, response.text
        return response.json()["jobs"][0]

    assert client.post(results, headers=outsider, json=query).status_code == 404
    assert client.put(f"{settings_path}/privacy", headers=headers, json={
        "allow_profile_processing": True, "allow_document_storage": False, "retention_days": 90,
    }).status_code == 200
    unauthorized = analyze(authorized=False)
    assert unauthorized["analysis"]["blockers"] == ["external_processing_not_authorized"]
    assert unauthorized["saved_availability"] == "verified_open" and unauthorized["verification_history"]
    assert analyze()["analysis"]["blockers"] == ["recorded_consent_required"]
    assert client.put(f"{settings_path}/consent/{purpose}", headers=headers,
                      json={"version": POLICY_VERSION, "accepted": True}).status_code == 200
    assert analyze()["analysis"]["blockers"] == ["budget_configuration_required"]
    assert not calls
    assert client.put(f"{settings_path}/budget", headers=headers, json={"cap": "0.50"}).status_code == 200
    with owner.connect() as db:
        snapshot = db.scalar(text("SELECT listing_snapshot_id FROM job_listing_snapshot"))
    with _analysis_lock(engine, snapshot, configuration(settings)[1]) as locked:
        assert locked
        assert analyze()["analysis"]["blockers"] == ["analysis_in_progress"]
        assert not calls
    generated = analyze()["analysis"]
    assert generated["status"] == "generated", generated
    assert generated["diagnostics"] == ["usage_receipt_unavailable"]
    assert generated["groups"][0]["relation"] == "any_of"
    assert generated["groups"][1]["evidence"].endswith("excluding Quebec.")
    assert len(calls) == 1 and "excluding Quebec" in calls[0] and "@example.com" not in calls[0]
    before = len(probes)
    login = client.post("/api/v1/auth/login", json={"email": account["email"], "password": "synthetic test password"})
    assert login.status_code == 200
    signed_in_again = {"Authorization": f"Bearer {login.json()['access_token']}"}
    reloaded = client.post(results, headers=signed_in_again, json=query).json()["jobs"][0]
    assert reloaded["analysis"]["status"] == "current" and len(probes) == before
    matched = client.post(matching, headers=signed_in_again, json=query)
    assert matched.status_code == 200, matched.text
    item, = matched.json()["jobs"]
    assert item["analysis_state"] == "current" and item["comparison_state"] == "current_analysis"
    assert item["mandatory_coverage"] == {"satisfied": 0, "unmet": 0, "unknown": 2}
    assert item["comparisons"][0]["requirement"]["relation"] == "any_of"
    assert item["comparisons"][1]["requirement"]["evidence"].endswith("excluding Quebec.")
    assert len(probes) == before and len(calls) == 1
    assert analyze(shared_headers)["analysis"]["status"] == "reused"
    assert len(calls) == 1
    with owner.connect() as db:
        reservation = db.execute(text("SELECT reservation_status, actual_amount FROM budget_reservation")).one()
        assert tuple(reservation) == ("uncertain", None)
        assert db.scalar(text("SELECT count(*) FROM model_usage_record")) == 0
    with pytest.raises(DBAPIError), owner.begin() as db:
        db.execute(text("UPDATE job_listing_verification SET outcome='unavailable'"))

    older = True
    outcome = "unavailable"
    old = client.post("/api/v1/jobs/validate", headers=headers, json=query).json()["jobs"][0]
    assert old["source_availability"] == "unavailable" and old["saved_availability"] == "verified_open"
    assert old["verification_history"][-1]["outcome"] == "unavailable"
    older = False
    outcome = "uncertain"
    unknown = analyze()["saved_availability"]
    assert unknown == "verified_open" and len(calls) == 1

    monkeypatch.setattr(settings, "llm_model_id", "configuration-change-test")
    assert client.post(results, headers=headers, json=query).json()["jobs"][0]["analysis"]["status"] == "stale"
    stale = client.post(matching, headers=headers, json=query).json()["jobs"][0]
    assert stale["analysis_state"] == "stale" and stale["comparison_state"] == "preliminary"
    assert all(item["requirement"]["kind"] != "skill" for item in stale["comparisons"])
    outcome = "verified_open"
    newer = original.model_copy(update={"description": original.description + "\nRemote work is hybrid."})
    billed_cost = Decimal("0")
    partial_model = True
    incomplete = analyze()
    assert incomplete["analysis"]["status"] == "incomplete" and incomplete["content_changed"]
    assert {"unsupported_terms", "uncovered_requirements"} <= set(incomplete["analysis"]["issues"])
    partial = client.post(matching, headers=headers, json=query).json()["jobs"][0]
    assert partial["analysis_state"] == "stale" and partial["comparison_state"] == "preliminary"
    assert partial["eligibility_status"] is None and partial["suitability"] is None
    basis = partial["preliminary_basis"]
    assert basis["provenance"] == "automatic_partial"
    assert basis["listing_snapshot_id"] == incomplete["analysis"]["listing_snapshot_id"]
    assert basis["configuration_hash"] == incomplete["analysis"]["configuration_hash"]
    assert any(comparison["requirement"]["items"] == ["Python", "SQL"] for comparison in partial["comparisons"])
    assert not any("Florida" in str(comparison) for comparison in partial["comparisons"])

    review_path = f"/api/v1/jobs/{query['job_ids'][0]}/requirement-review"
    assert client.get(review_path, headers=outsider).status_code == 404
    private = client.get(review_path, headers=headers)
    assert private.status_code == 200 and private.headers["cache-control"] == "no-store"
    assert private.json()["automatic_status"] == "incomplete"
    shared = client.get(review_path, headers=shared_headers)
    assert shared.status_code == 200 and shared.json()["automatic_status"] == "not_retained"
    assert not any(row["provenance"] == "automatic_partial" for row in shared.json()["passages"])

    draft = {"listing_snapshot_id": basis["listing_snapshot_id"], "configuration_hash": basis["configuration_hash"],
             "reviewed_full_listing": False, "decisions": [{"evidence_id": 0, "action": "correct", "groups": [
                 {"evidence_id": 0, "kind": "skill", "relation": "any_of", "priority": "mandatory", "items": ["Python", "SQL"]},
             ]}]}
    preview = client.post(review_path, headers=headers, json=draft)
    assert preview.status_code == 200 and not preview.json()["review_checks_passed"]
    assert preview.json()["passages"][0]["provenance"] == "human_review_draft"
    assert client.post(review_path, headers=headers, json={**draft, "listing_snapshot_id": str(uuid4())}).status_code == 409
    assert len(calls) == 2
    with owner.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM job_listing_snapshot")) == 2
        assert db.scalar(text("SELECT count(*) FROM job_analysis")) == 1
    repair_model = True
    monkeypatch.setattr(settings, "llm_max_retries", 1)
    repaired = analyze()["analysis"]
    assert repaired["status"] == "generated" and len(repaired["groups"]) == 2
    assert client.get(review_path, headers=headers).status_code == 200
    assert len(calls) == 4
    with owner.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM budget_reservation")) == 3
        assert db.scalar(text("SELECT count(*) FROM model_usage_record")) == 3
        assert db.scalar(text("SELECT max(reserved_amount) FROM budget_reservation")) == Decimal("0.20")
    outcome = "unavailable"
    closed = analyze()
    assert closed["analysis"]["status"] == "unavailable" and closed["saved_availability"] == "unavailable"
    excluded = client.post(matching, headers=headers, json=query).json()["jobs"][0]
    assert excluded["comparison_state"] == "unavailable" and not excluded["comparisons"]
    assert len(calls) == 4
    assert client.post(results, headers=headers, json=query).json()["jobs"][0]["source_availability"] == "unavailable"

    outcome = "verified_open"
    assert client.post("/api/v1/jobs/validate", headers=headers, json=query).json()["jobs"][0]["saved_availability"] == "unavailable"
    reopen = True
    assert client.post("/api/v1/jobs/validate", headers=headers, json=query).json()["jobs"][0]["saved_availability"] == "verified_open"
    with owner.begin() as db:
        db.execute(text("""INSERT INTO job_source_listing(job_id,source_id,external_job_id,source_url,source_status)
            SELECT :job,s.source_id,:posting,'https://jobs.lever.co/spotify/example','uncertain'
            FROM job_source s WHERE s.source_key='lever:global:spotify'"""),
                   {"job": UUID(query["job_ids"][0]), "posting": str(uuid4())})
    outcome = "unavailable"
    assert analyze()["saved_availability"] == "verified_open"
    with owner.begin() as db:
        db.execute(text("UPDATE candidate_profile SET profile_version=profile_version+1 WHERE user_id=:owner"),
                   {"owner": UUID(account["user_id"])})
    assert client.post("/api/v1/jobs/validate", headers=headers, json=query).status_code == 404
    assert client.post(results, headers=signed_in_again, json=query).json()["jobs"][0]["verification_history"]
    historical = client.post(matching, headers=signed_in_again, json=query).json()["jobs"][0]
    assert historical["comparison_state"] == "historical" and not historical["comparisons"]

