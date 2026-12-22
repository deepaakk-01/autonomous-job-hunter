"""Validate Phase 5B using isolated PostgreSQL and synthetic, grounded analyses."""

import json
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import CandidateDocument, CandidateFact, FactEvidence, ResumeParseRun, RoleSuggestion, RoleSuggestionEvidence
from app.services import discovery_persistence
from app.services.job_requirement_analysis import configuration, extract
from .test_candidate_fact_review import _auth_client
from .test_identity_profile_migration import migrated_postgres_schema
from .test_job_discovery_persistence import BOARD, Connector, posting, seed_roles
from .test_runtime_permissions import runtime_api


_DESCRIPTION = ("Payroll is required.\n1 year of professional experience is required.\n"
                "Maximum 1 year of professional experience is required.")


class FixtureAnalysis:
    def invoke_structured(self, **_kwargs):
        return {"complete": True, "requirements": [
            {"kind": "skill", "relation": "single", "evidence_id": 0, "items": ["Payroll"]},
            {"kind": "professional_experience", "relation": "single",
             "evidence_id": 1, "items": ["1 year"]},
            {"kind": "professional_experience", "relation": "single",
             "evidence_id": 2, "items": ["1 year"]},
        ]}


def seed_match_facts(owner, candidate):
    seed_roles(owner, candidate)
    with Session(owner) as session, session.begin():
        master = session.scalar(select(CandidateDocument.document_id).where(CandidateDocument.candidate_id == candidate))
        run = ResumeParseRun(document_id=master, parser_version="matching-fixture", status="started")
        session.add(run)
        session.flush()
        ids = []
        for kind, value, excerpt in (
            ("technical_skill", "Payroll", "Payroll"),
            ("employment_experience", {"summary": "Total professional experience: 2 years", "details": []},
             "Total professional experience: 2 years"),
        ):
            fact = CandidateFact(candidate_id=candidate, parse_run_id=run.parse_run_id,
                                 fact_type=kind, fact_value=value, verification_status="pending")
            session.add(fact)
            session.flush()
            session.add(FactEvidence(fact_id=fact.fact_id, document_id=master, evidence_type="resume_excerpt",
                                     page_number=1, excerpt=excerpt))
            ids.append(fact.fact_id)
        session.flush()
        run.status = "completed"
        run.completed_at = func.clock_timestamp()
    return ids


def seed_role_evidence(owner, candidate, fact):
    seed_roles(owner, candidate, create_master=False)
    with Session(owner) as session, session.begin():
        role = session.scalar(select(RoleSuggestion).where(RoleSuggestion.candidate_id == candidate)
                              .order_by(RoleSuggestion.based_on_profile_version.desc(), RoleSuggestion.created_at.desc()))
        session.add(RoleSuggestionEvidence(role_id=role.role_id, fact_id=fact, evidence_reason="Confirmed payroll skill."))


def seed_analyses(owner, ids, *, replace_settings=None):
    result = extract(FixtureAnalysis(), _DESCRIPTION, max_input=10_000, max_output=800)
    assert not result.issues and len(result.groups) == 3
    assert all(group.priority == "mandatory" for group in result.groups)
    config, digest = configuration(replace_settings or settings)
    requirements = json.dumps([group.model_dump(mode="json") for group in result.groups])
    with owner.begin() as connection:
        for number, job in enumerate(ids):
            connection.execute(text("""INSERT INTO job_analysis (
                job_id,listing_snapshot_id,analysis_version,analysis_configuration,configuration_hash,
                requirements,eligibility,analysis_status)
                SELECT j.job_id,n.listing_snapshot_id,1,CAST(:config AS jsonb),:digest,
                    CAST(:requirements AS jsonb),'{}','completed'
                FROM job j JOIN job_source_listing l USING(job_id) JOIN job_listing_snapshot n USING(listing_id)
                WHERE j.job_id=:job"""), {"job": UUID(job), "config": json.dumps(config), "digest": digest,
                                         "requirements": requirements})
            if number < 2:
                connection.execute(text("UPDATE job SET deadline_at=:deadline WHERE job_id=:job"),
                                   {"job": UUID(job), "deadline": datetime.now(UTC) + timedelta(days=3-number)})


def test_scored_matches_are_atomic_ranked_owned_and_historical(runtime_api, migrated_postgres_schema, monkeypatch):
    client, _, runtime, _ = runtime_api
    owner, _ = migrated_postgres_schema
    email = f"match-{uuid4()}@example.com"
    account, headers = _auth_client(client, email)
    outsider, other = _auth_client(client, f"other-{uuid4()}@example.com")
    candidate = UUID(account["candidate_profile"]["candidate_id"])
    user = UUID(account["user_id"])
    facts = seed_match_facts(owner, candidate)
    for fact in facts:
        assert client.post(f"/api/v1/onboarding/facts/{fact}/review", headers=headers, json={"action": "confirm"}).status_code == 201
    seed_role_evidence(owner, candidate, facts[0])
    monkeypatch.setattr(discovery_persistence, "BOARDS", (BOARD,))
    observed_at = datetime.now(UTC)
    run = discovery_persistence.run_discovery(runtime, user, candidate, Connector([
        posting(number, description=_DESCRIPTION, when=observed_at) for number in (123, 124, 125)
    ]))
    ids = [job["job_id"] for job in run["jobs"]]
    assert len(ids) == 3
    seed_analyses(owner, ids)
    path = "/api/v1/jobs/matches"

    def compare_now():
        response = client.post("/api/v1/jobs/match", headers=headers, json={"job_ids": ids})
        assert response.status_code == 200, response.text
        return response.json()["jobs"]

    with ThreadPoolExecutor(2) as pool:
        first, second = list(pool.map(lambda _: compare_now(), range(2)))
    assert [row["match_id"] for row in first] == [row["match_id"] for row in second]
    assert [(row["eligibility_status"], row["suitability"] and row["suitability"]["score"], row["score_blockers"])
            for row in first] == [("ineligible", "82.14", [])] * 3
    assert all(row["suitability"]["coverage_band"] == "100" for row in first)
    assert {ref["role"] for ref in first[0]["suitability"]["fact_evidence_roles"] if ref["fact_id"] == str(facts[1])} == {
        "supports_requirement", "documents_explicit_gap",
    }
    assert [row["job_id"] for row in client.get(path, headers=headers).json()["jobs"]] == [ids[1], ids[0], ids[2]]
    paged = client.get(path + "?offset=1&limit=1", headers=headers).json()
    assert paged["total"] == 3 and paged["jobs"][0]["cohort_rank"] == 2
    detail = path + "/" + first[0]["match_id"]
    assert client.get(detail, headers=other).status_code == 404
    assert client.get(path, headers=other).json()["total"] == 0
    assert client.get(path).status_code == 401
    login = client.post("/api/v1/auth/login", json={"email": email, "password": "synthetic test password"})
    signed_in = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get(detail, headers=signed_in).json() == first[0]
    with owner.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM job_match")) == 3
        relations = dict(db.execute(text("""SELECT fact_id,relation_type FROM job_match_fact
            WHERE match_id=:id"""), {"id": UUID(first[0]["match_id"])}).all())
        assert relations[facts[0]] == "supports_requirement"
        assert relations[facts[1]] == "supports_and_documents_explicit_gap"
        assert db.scalar(text("SELECT count(*) FROM model_usage_record")) == 0
    with pytest.raises(DBAPIError), runtime.begin() as db:
        db.execute(text("SELECT * FROM job_match"))
    foreign_candidate = UUID(outsider["candidate_profile"]["candidate_id"])
    foreign_fact, _ = seed_match_facts(owner, foreign_candidate)
    with pytest.raises(DBAPIError), owner.begin() as db:
        db.execute(text("""INSERT INTO job_match_fact(match_id,fact_id,relation_type)
            VALUES (:match,:fact,'supports_requirement')"""), {"match": UUID(first[0]["match_id"]), "fact": foreign_fact})
    config, digest = configuration(settings)
    with owner.connect() as db:
        analysis = db.scalar(text("SELECT analysis_id FROM job_match WHERE match_id=:id"),
                             {"id": UUID(first[0]["match_id"])})
    with runtime.connect() as db:
        basis = db.scalar(text("SELECT job_match_profile(:user,:candidate)"), {"user": user, "candidate": candidate})
    write = text("""SELECT job_match_write(:user,:candidate,:job,:analysis,CAST(:basis AS jsonb),
        CAST(:config AS jsonb),:digest,CAST(:result AS jsonb))""")
    write_params = {"user": user, "candidate": candidate, "job": UUID(ids[0]), "analysis": analysis,
                    "config": json.dumps(config), "digest": digest, "result": json.dumps(first[0])}
    with runtime.begin() as db:
        yesterday = (datetime.now(UTC).date()-timedelta(days=1)).isoformat()
        assert db.scalar(write, {**write_params, "basis": json.dumps({**basis, "evaluation_period": yesterday})}) is None
    bad = deepcopy(first[0])
    comparison = bad["comparisons"][0]
    comparison["satisfied"] = None
    comparison["candidate_evidence"][0]["fact_id"] = str(foreign_fact)
    with pytest.raises(DBAPIError, match="Assessment fact snapshot denied"), runtime.begin() as db:
        db.scalar(write, {**write_params, "basis": json.dumps(basis), "result": json.dumps(bad)})
    with owner.begin() as db:
        old_id = db.scalar(text("""INSERT INTO job_match(candidate_id,job_id,analysis_id,profile_version,
            candidate_fact_snapshot_hash,match_score,eligibility_status,score_breakdown,matched_skills,
            missing_skills,match_reasons,evaluated_at)
            SELECT candidate_id,job_id,analysis_id,profile_version,candidate_fact_snapshot_hash,match_score,
                eligibility_status,jsonb_set(score_breakdown,'{evaluation_period}',
                    to_jsonb(((evaluated_at AT TIME ZONE 'UTC')::date-1)::text)),
                matched_skills,missing_skills,match_reasons,evaluated_at-interval '1 day'
            FROM job_match WHERE match_id=:id RETURNING match_id"""), {"id": UUID(first[0]["match_id"])})
        db.execute(text("UPDATE job SET deadline_at=NULL WHERE job_id=ANY(:ids)"), {"ids": list(map(UUID, ids))})
    assert client.get(f"{path}/{old_id}", headers=headers).json()["assessment_status"] == "historical"
    assert [row["job_id"] for row in client.get(path, headers=headers).json()["jobs"]] == sorted(ids)
    with owner.begin() as db:
        db.execute(text("UPDATE job SET listing_status='verified_open' WHERE job_id=:id"), {"id": UUID(ids[0])})
    ranked = client.get(path, headers=headers).json()["jobs"]
    assert [(row["availability"], row["cohort_rank"]) for row in ranked] == [
        ("verified_open", 1), ("uncertain", 1), ("uncertain", 2),
    ]
    original_model = settings.llm_model_id
    monkeypatch.setattr(settings, "llm_model_id", "configuration-changed")
    assert client.get(path, headers=headers).json()["total"] == 0
    assert client.get(detail, headers=headers).json()["assessment_status"] == "historical"
    monkeypatch.setattr(settings, "llm_model_id", original_model)
    with owner.begin() as db:
        db.execute(text("UPDATE job_source_listing SET listing_hash='changed' WHERE job_id=:id"), {"id": UUID(ids[0])})
    assert client.get(path, headers=headers).json()["total"] == 2
    with owner.begin() as db:
        db.execute(text("UPDATE candidate_profile SET profile_version=profile_version+1 WHERE candidate_id=:id"), {"id": candidate})
    assert client.get(path, headers=headers).json()["total"] == 0
    history = client.get(path + "?view=history", headers=headers).json()
    assert history["total"] == 4 and all(row["cohort_rank"] is None for row in history["jobs"])
