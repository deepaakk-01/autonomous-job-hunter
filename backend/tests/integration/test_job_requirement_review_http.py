"""Browser API flow for durable, candidate-owned reviews and scores."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.ai_admission import verified_route_resolver
from app.core.config import settings
from app.main import app
from app.services import discovery_persistence
from .test_candidate_fact_review import _auth_client
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_discovery_persistence import BOARD, Connector, posting, seed_roles
from .test_job_matching_http import _DESCRIPTION, seed_analyses, seed_match_facts, seed_role_evidence
from .test_runtime_permissions import runtime_api


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_requirement_review_history"], indirect=True)
def test_durable_review_browser_contract_and_scored_history(runtime_api, migrated_postgres_schema, monkeypatch):
    client, _, runtime, _ = runtime_api
    owner, _ = migrated_postgres_schema

    def forbid_provider():
        pytest.fail("Review or matching attempted to resolve an external AI route")

    monkeypatch.setitem(app.dependency_overrides, verified_route_resolver, forbid_provider)
    monkeypatch.setattr(discovery_persistence, "BOARDS", (BOARD,))
    account, headers = _auth_client(client, f"review-{uuid4()}@example.com")
    other_account, other = _auth_client(client, f"other-review-{uuid4()}@example.com")
    candidate = UUID(account["candidate_profile"]["candidate_id"])
    other_candidate = UUID(other_account["candidate_profile"]["candidate_id"])
    facts = seed_match_facts(owner, candidate)
    for fact in facts:
        assert client.post(f"/api/v1/onboarding/facts/{fact}/review", headers=headers,
                           json={"action": "confirm"}).status_code == 201
    seed_role_evidence(owner, candidate, facts[0])
    seed_roles(owner, other_candidate)
    descriptions = [posting(501, description=_DESCRIPTION),
                    posting(502, description="Payroll is required.\nYou must live in Canada.")]
    for user, profile in ((account, candidate), (other_account, other_candidate)):
        run = discovery_persistence.run_discovery(runtime, UUID(user["user_id"]), profile, Connector(descriptions))
        assert run["total"] == 2
    saved = client.get("/api/v1/jobs", headers=headers).json()["jobs"]
    job = next(row["job_id"] for row in saved if row["description"] == _DESCRIPTION)
    unscored_job = next(row["job_id"] for row in saved if row["job_id"] != job)
    path = f"/api/v1/jobs/{job}/requirement-review"
    match_path = "/api/v1/jobs/match"

    def ok(response):
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    def basis(preview):
        return {key: preview[key] for key in ("listing_snapshot_id", "configuration_hash")}

    def edit(preview):
        return {key: preview["persisted"][key] for key in ("review_id", "edit_version")}

    def save(endpoint, preview, decisions, *, attest=False, update=False):
        data = {**basis(preview), "decisions": decisions, "reviewed_full_listing": attest}
        if update:
            data.update(edit(preview))
        return client.post(f"{endpoint}/draft", headers=headers, json=data)

    def finalize(endpoint, preview, confirmed=True):
        return client.post(f"{endpoint}/finalize", headers=headers,
                           json={**basis(preview), **edit(preview), "confirm": confirmed})

    assert client.get(path).status_code == 401
    fresh = ok(client.get(path, headers=headers))
    assert fresh["persisted"] is None and fresh["relevant_passages"] == 3
    # Simultaneous creators and editors each leave exactly one winning write.
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _: save(path, fresh, []), range(2)))
    assert sorted(response.status_code for response in attempts) == [200, 409]
    draft = ok(client.get(path, headers=headers))
    assert draft["persisted"]["review_version"] == 1
    assert client.get(path, headers=other, params={"review_id": edit(draft)["review_id"]}).status_code == 404
    assert ok(client.get(f"{path}/history", headers=other))["total"] == 0
    assert finalize(path, draft, confirmed=False).status_code == 422
    assert finalize(path, draft).status_code == 422
    assert client.post(match_path, headers=headers, json={"job_ids": [job], "review_id": edit(draft)["review_id"]}).status_code == 409

    decisions = [{"evidence_id": row["evidence_id"], "action": "keep"} for row in draft["passages"]]
    bad = [{"evidence_id": 0, "action": "correct", "groups": [
        {"evidence_id": 0, "kind": "skill", "priority": "mandatory", "relation": "single", "items": ["Kubernetes"]},
    ]}]
    assert save(path, draft, bad, attest=True, update=True).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        edits = list(pool.map(lambda _: save(path, draft, decisions, attest=True, update=True), range(2)))
    assert sorted(response.status_code for response in edits) == [200, 409]
    checked = ok(client.get(path, headers=headers))
    assert checked["review_checks_passed"] and checked["persisted"]["edit_version"] == 2
    preview = ok(client.post(path, headers=headers, json={**basis(checked), **edit(checked), "decisions": decisions,
                                                        "reviewed_full_listing": True}))
    assert preview["review_checks_passed"]
    final = ok(finalize(path, checked))
    assert final["persisted"]["review_status"] == "validated" and final["persisted"]["edit_version"] == 3
    assert save(path, final, decisions, attest=True, update=True).status_code == 409

    selected = {"job_ids": [job], "review_id": edit(final)["review_id"]}
    assert client.post(match_path, headers=other, json=selected).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        matched = list(pool.map(lambda _: ok(client.post(match_path, headers=headers, json=selected))["jobs"][0], range(2)))
    result = matched[0]
    assert result["match_id"] == matched[1]["match_id"]
    assert result["suitability"] and result["suitability"]["coverage"] == "100.00"
    assert result["analysis_provenance"] == "human_reviewed" and result["review_version"] == 1
    assert ok(client.get(f"/api/v1/jobs/matches/{result['match_id']}", headers=headers))["assessment_status"] == "current"

    seed_analyses(owner, [job])
    automatic = ok(client.post(match_path, headers=headers, json={"job_ids": [job]}))["jobs"][0]
    assert automatic["analysis_provenance"] == "automatic" and automatic["assessment_status"] == "historical"
    assert ok(client.get("/api/v1/jobs/matches", headers=headers))["total"] == 1
    second = ok(save(path, fresh, decisions, attest=True))
    assert second["persisted"]["review_version"] == 2
    second = ok(finalize(path, second))
    newer = ok(client.post(match_path, headers=headers, json={"job_ids": [job], "review_id": edit(second)["review_id"]}))["jobs"][0]
    assert newer["assessment_status"] == "current" and newer["review_version"] == 2
    assert ok(client.post(match_path, headers=headers, json=selected))["jobs"][0]["assessment_status"] == "historical"
    history = ok(client.get("/api/v1/jobs/matches?view=history", headers=headers))
    assert history["total"] == 3 and {row["match_id"] for row in history["jobs"]} == {result["match_id"], newer["match_id"], automatic["match_id"]}
    versions = ok(client.get(f"{path}/history", headers=headers))
    assert [row["review_version"] for row in versions["reviews"]] == [2, 1]
    assert ok(client.get(path, headers=headers, params={"review_id": edit(final)["review_id"]}))["persisted"]["review_version"] == 1

    unknown_path = f"/api/v1/jobs/{unscored_job}/requirement-review"
    source = ok(client.get(unknown_path, headers=headers))
    reviewed = ok(save(unknown_path, source, [{"evidence_id": 0, "action": "keep"},
                                            {"evidence_id": 1, "action": "unresolved"}], attest=True))
    reviewed = ok(finalize(unknown_path, reviewed))
    withheld = ok(client.post(match_path, headers=headers, json={"job_ids": [unscored_job],
                "review_id": edit(reviewed)["review_id"]}))["jobs"][0]
    assert withheld["analysis_provenance"] == "human_reviewed" and withheld["match_id"] is None
    assert withheld["suitability"] is None and "unresolved_mandatory_conditions" in withheld["score_blockers"]

    with pytest.raises(DBAPIError), owner.begin() as db:
        db.execute(text("UPDATE job_requirement_review SET reviewed_at=now() WHERE review_id=:review"),
                   {"review": UUID(edit(final)["review_id"])})
    with pytest.raises(DBAPIError), runtime.connect() as db:
        db.execute(text("SELECT * FROM job_requirement_review"))
    with owner.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM job_match WHERE num_nonnulls(analysis_id,review_id)=1")) == 3
        assert db.scalar(text("SELECT count(*) FROM model_usage_record")) == 0
    for refs in (("NULL", "NULL"), ("a.analysis_id", "m.review_id")):
        with pytest.raises(DBAPIError, match="ck_job_match_one_analysis"), owner.begin() as db:
            db.execute(text(f"""INSERT INTO job_match(candidate_id,job_id,analysis_id,review_id,profile_version,
              candidate_fact_snapshot_hash,match_score,eligibility_status,score_breakdown,matched_skills,missing_skills,
              match_reasons,evaluated_at) SELECT m.candidate_id,m.job_id,{refs[0]},{refs[1]},m.profile_version,
              m.candidate_fact_snapshot_hash,m.match_score,m.eligibility_status,m.score_breakdown,m.matched_skills,m.missing_skills,
              m.match_reasons,m.evaluated_at FROM job_match m JOIN job_analysis a USING(job_id) WHERE m.match_id=:match"""),
              {"match": UUID(result["match_id"])})

    stale = ok(save(path, fresh, decisions, attest=True))
    original_model = settings.llm_model_id
    monkeypatch.setattr(settings, "llm_model_id", "incompatible-test-configuration")
    assert finalize(path, stale).status_code == 409
    assert ok(client.get(f"{path}/history", headers=headers))["reviews"][0]["stale"] is True
    monkeypatch.setattr(settings, "llm_model_id", original_model)
    discovery_persistence.run_discovery(runtime, UUID(account["user_id"]), candidate,
        Connector([posting(501, description=_DESCRIPTION + "\nRust is preferred.")]))
    assert finalize(path, stale).status_code == 409
    assert client.post(match_path, headers=headers, json=selected).status_code == 409
    assert ok(client.get(f"/api/v1/jobs/matches/{result['match_id']}", headers=headers))["assessment_status"] == "historical"
