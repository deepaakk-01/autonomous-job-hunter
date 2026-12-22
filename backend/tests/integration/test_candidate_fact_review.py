"""Isolated PostgreSQL review, security, and HTTP onboarding coverage."""
from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.endpoints.onboarding import get_processing_service_factory
from app.core import config as config_module
from app.main import app
from app.models import CandidateDocument, CandidateFact, CandidateFactReview, FactEvidence, ResumeParseRun
from app.schemas.candidate_facts import ModelExtraction
from app.services.candidate_fact_extraction import CandidateFactExtractionService
from app.services.candidate_fact_persistence import CandidateFactPersistenceService
from app.services.candidate_fact_review import CandidateFactReviewService, FactNotFoundError, FactReviewConflictError
from app.services.resume_parsing import ParsedResume, SourceLocation, SourceSegment
from .test_identity_profile_migration import _new_candidate, _new_document, migrated_postgres_schema
from .test_runtime_permissions import runtime_api


class SyntheticParser:
    def parse_document(self, session, *, candidate_id, document_id):
        document = session.scalar(select(CandidateDocument).where(
            CandidateDocument.candidate_id == candidate_id,
            CandidateDocument.document_id == document_id,
        ))
        assert document is not None
        from pypdf import __version__
        return ParsedResume(
            document_id=document_id, source_file_hash=document.file_hash,
            document_format="pdf", extracted_text="Python SQL Docker",
            source_segments=(SourceSegment(
                text="Python SQL Docker", location=SourceLocation(kind="pdf_page", page_number=1),
            ),), parser_id=f"pypdf/{__version__}",
        )


class SyntheticModel:
    requires_external_processing = True

    def invoke_structured(self, **_kwargs):
        return {"facts": [
            {"fact_type": "technical_skill", "fact_value": name,
             "evidence": [{"segment_id": "segment-000001", "quote": name}]}
            for name in ("Python", "SQL", "Docker")
        ]}


def _auth_client(client: TestClient, email: str):
    registration = client.post("/api/v1/auth/register", json={
        "email": email, "password": "synthetic test password",
    })
    assert registration.status_code == 201
    login = client.post("/api/v1/auth/login", json={
        "email": email, "password": "synthetic test password",
    })
    assert login.status_code == 200
    return registration.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


def _seed_fact(engine):
    candidate = _new_candidate(f"review-{uuid4()}@example.test")
    with Session(engine) as session:
        session.add(candidate)
        session.flush()
        candidate_id, user_id = candidate.candidate_id, candidate.user_id
        document = _new_document(candidate_id, document_type="master_resume", is_current_master=True, is_immutable=True, mime_type="application/pdf")
        session.add(document)
        session.flush()
        run = ResumeParseRun(document_id=document.document_id, parser_version="pypdf/test", status="started")
        session.add(run)
        session.flush()
        fact = CandidateFact(candidate_id=candidate_id, parse_run_id=run.parse_run_id,
                             fact_type="technical_skill", fact_value="Python", verification_status="pending")
        session.add(fact)
        session.flush()
        session.add(FactEvidence(fact_id=fact.fact_id, document_id=document.document_id,
                                 evidence_type="resume_excerpt", page_number=1, excerpt="Python"))
        session.flush()
        run.status = "completed"
        run.completed_at = func.clock_timestamp()
        session.commit()
        return candidate_id, user_id, fact.fact_id, document.document_id


def test_intelligence_reads_only_owned_confirmed_current_employment(runtime_api, migrated_postgres_schema):
    client, _, _, _ = runtime_api
    owner, _ = migrated_postgres_schema
    account, headers = _auth_client(client, f"intelligence-{uuid4()}@example.com")
    _, other = _auth_client(client, f"other-{uuid4()}@example.com")
    candidate = UUID(account["candidate_profile"]["candidate_id"])
    with Session(owner) as session, session.begin():
        document = _new_document(candidate, document_type="master_resume", is_current_master=True,
                                 is_immutable=True, mime_type="application/pdf")
        session.add(document)
        session.flush()
        run = ResumeParseRun(document_id=document.document_id, parser_version="pypdf/test", status="started")
        session.add(run)
        session.flush()
        facts = [CandidateFact(candidate_id=candidate, parse_run_id=run.parse_run_id,
                               fact_type=kind, fact_value={"summary": title, "details": [dates]}, verification_status="pending")
                 for kind, title, dates in (
                     ("employment_experience", "Order Coordinator", "Jan 2022 to Dec 2023"),
                     ("employment_experience", "Freelance Order Coordinator", "Jan 2020 to Dec 2024"),
                     ("project", "Academic project", "Jan 2020 to Dec 2024"),
                 )]
        session.add_all(facts)
        session.flush()
        session.add_all(FactEvidence(fact_id=item.fact_id, document_id=document.document_id, evidence_type="resume_excerpt", page_number=1,
                                     excerpt=f"{item.fact_value['summary']}. {item.fact_value['details'][0]}") for item in facts)
        session.flush()
        first, _, project = [item.fact_id for item in facts]
        run.status = "completed"
        run.completed_at = func.clock_timestamp()
    endpoint = "/api/v1/onboarding/intelligence"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=headers).json()["professional_months"] is None
    for fact_id in (first, project):
        assert client.post(f"/api/v1/onboarding/facts/{fact_id}/review", headers=headers, json={"action": "confirm"}).status_code == 201
    outcome = client.get(endpoint, headers=headers)
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()["professional_months"] == 24
    assert [item["fact_id"] for item in outcome.json()["periods"]] == [str(first)]
    assert client.get(endpoint, headers=other).json()["periods"] == []


def test_http_upload_process_review_and_current_confirmed_filter(runtime_api, monkeypatch):
    client, sessions, runtime_engine, _ = runtime_api
    registration, headers = _auth_client(client, f"onboard-{uuid4()}@example.com")
    _, other_headers = _auth_client(client, f"other-{uuid4()}@example.com")
    uploaded = client.post("/api/v1/documents/resume", headers=headers,
        files={"file": ("resume.pdf", io.BytesIO(b"%PDF-1.7 synthetic onboarding"), "application/pdf")})
    assert uploaded.status_code == 201
    monkeypatch.setattr(config_module.settings, "llm_external_processing_enabled", True)
    from .test_candidate_fact_persistence import _synthetic_admission

    model = SyntheticModel()
    app.dependency_overrides[get_processing_service_factory] = lambda: lambda: CandidateFactPersistenceService(
        CandidateFactExtractionService(model),
        parser=SyntheticParser(), session_factory=sessions, admission=_synthetic_admission(model),
    )
    denied = client.post("/api/v1/onboarding/process", headers=headers, json={})
    assert denied.status_code == 403
    assert client.get("/api/v1/onboarding/facts").status_code == 401
    processed = client.post("/api/v1/onboarding/process", headers=headers,
                            json={"external_processing_authorized": True})
    assert processed.status_code == 200, processed.text
    assert processed.json()["status"] == "completed"
    assert processed.json()["fact_count"] == 3
    duplicate = client.post("/api/v1/onboarding/process", headers=headers,
                            json={"external_processing_authorized": True})
    assert duplicate.status_code == 200 and duplicate.json()["reused"] is True
    run = client.get("/api/v1/onboarding/processing", headers=headers)
    assert run.status_code == 200 and run.json()["status"] == "completed"
    listed = client.get("/api/v1/onboarding/facts", headers=headers)
    assert listed.status_code == 200
    facts = {item["fact_value"]: item for item in listed.json()["facts"]}
    assert set(facts) == {"Python", "SQL", "Docker"}
    assert all(item["verification_status"] == "pending" for item in facts.values())
    assert facts["Python"]["evidence"][0]["excerpt"] == "Python"
    assert "candidate_id" not in listed.text
    assert client.get("/api/v1/onboarding/confirmed-facts", headers=headers).json() == {"facts": []}
    python_id = facts["Python"]["fact_id"]
    assert client.post(f"/api/v1/onboarding/facts/{python_id}/review", headers=other_headers,
                       json={"action": "confirm"}).status_code == 404
    confirmed = client.post(f"/api/v1/onboarding/facts/{python_id}/review", headers=headers,
                            json={"action": "confirm"})
    assert confirmed.status_code == 201, confirmed.text
    assert client.post(f"/api/v1/onboarding/facts/{python_id}/review", headers=headers,
                       json={"action": "confirm"}).status_code == 409
    rejected = client.post(f"/api/v1/onboarding/facts/{facts['Docker']['fact_id']}/review",
                           headers=headers, json={"action": "reject"})
    assert rejected.status_code == 201
    assert client.post(f"/api/v1/onboarding/facts/{facts['SQL']['fact_id']}/review", headers=headers,
                       json={"action": "correct", "new_value": {"summary": "SQL", "details": []}}).status_code == 422
    corrected = client.post(f"/api/v1/onboarding/facts/{facts['SQL']['fact_id']}/review",
                            headers=headers, json={"action": "correct", "new_value": "PostgreSQL"})
    assert corrected.status_code == 201, corrected.text
    corrected_id = corrected.json()["resulting_fact_id"]
    assert corrected_id
    current = client.get("/api/v1/onboarding/facts", headers=headers).json()["facts"]
    replacement = next(item for item in current if item["fact_id"] == corrected_id)
    assert replacement["supersedes_fact_id"] == facts["SQL"]["fact_id"]
    assert replacement["verification_status"] == "pending"
    assert replacement["evidence"] == []
    assert not any(item["fact_id"] == facts["SQL"]["fact_id"] for item in current)
    assert client.get("/api/v1/onboarding/progress", headers=headers).json() == {
        "total": 3, "pending": 1, "confirmed": 1, "rejected": 1,
    }
    eligible = client.get("/api/v1/onboarding/confirmed-facts", headers=headers).json()["facts"]
    assert [item["fact_value"] for item in eligible] == ["Python"]
    assert client.post(f"/api/v1/onboarding/facts/{corrected_id}/review", headers=headers,
                       json={"action": "confirm"}).status_code == 201
    assert {item["fact_value"] for item in client.get(
        "/api/v1/onboarding/confirmed-facts", headers=headers).json()["facts"]} == {"Python", "PostgreSQL"}
    with sessions() as session:
        assert session.query(CandidateFactReview).count() == 4
        original = session.get(CandidateFact, UUID(facts["SQL"]["fact_id"]))
        assert original.fact_value == "SQL" and original.verification_status == "pending"
        assert session.query(FactEvidence).filter(FactEvidence.fact_id == UUID(corrected_id)).count() == 0
    replacement_upload = client.post("/api/v1/documents/resume", headers=headers,
        files={"file": ("new.pdf", io.BytesIO(b"%PDF-1.7 replacement onboarding"), "application/pdf")})
    assert replacement_upload.status_code == 201
    assert client.get("/api/v1/onboarding/confirmed-facts", headers=headers).json() == {"facts": []}
    assert client.get("/api/v1/onboarding/progress", headers=headers).json()["total"] == 0
    assert client.post(f"/api/v1/onboarding/facts/{facts['SQL']['fact_id']}/review",
                       headers=headers, json={"action": "confirm"}).status_code == 409


def test_review_concurrency_and_direct_runtime_bypass(migrated_postgres_schema):
    migration_engine, config = migrated_postgres_schema
    candidate_id, user_id, fact_id, document_id = _seed_fact(migration_engine)
    runtime_engine = create_engine(config.attributes["runtime_url"])
    sessions = sessionmaker(bind=runtime_engine)
    try:
        with runtime_engine.connect() as connection:
            with pytest.raises(DBAPIError):
                with connection.begin():
                    connection.execute(text(
                        "SELECT review_candidate_fact(:fact, :wrong_user, 'confirm', NULL, NULL)"
                    ), {"fact": fact_id, "wrong_user": uuid4()})
        def attempt():
            with sessions() as session:
                try:
                    CandidateFactReviewService().review(
                        session, candidate_id=candidate_id, user_id=user_id,
                        fact_id=fact_id, action="confirm",
                    )
                    return "confirmed"
                except FactReviewConflictError:
                    return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: attempt(), range(2)))
        assert sorted(outcomes) == ["confirmed", "conflict"]
        with runtime_engine.connect() as connection:
            assert not connection.scalar(text("SELECT has_column_privilege(current_user, 'candidate_fact', 'verification_status', 'UPDATE')"))
            assert not connection.scalar(text("SELECT has_table_privilege(current_user, 'candidate_fact_review', 'INSERT')"))
        for sql, params in (
            ("UPDATE candidate_fact SET verification_status='rejected' WHERE fact_id=:fact", {"fact": fact_id}),
            ("INSERT INTO candidate_fact_review (fact_id, reviewed_by_user_id, action) VALUES (:fact,:user,'reject')", {"fact": fact_id, "user": user_id}),
            ("DELETE FROM candidate_fact_review WHERE fact_id=:fact", {"fact": fact_id}),
        ):
            with runtime_engine.connect() as connection:
                with pytest.raises(DBAPIError):
                    with connection.begin():
                        connection.execute(text(sql), params)
    finally:
        runtime_engine.dispose()


def test_correction_and_review_failure_roll_back_atomically(migrated_postgres_schema):
    migration_engine, config = migrated_postgres_schema
    candidate_id, user_id, fact_id, _ = _seed_fact(migration_engine)
    runtime_engine = create_engine(config.attributes["runtime_url"])
    try:
        with migration_engine.begin() as connection:
            connection.execute(text("""
                CREATE FUNCTION fail_synthetic_review_insert() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    RAISE EXCEPTION 'synthetic review write failure';
                END $$
            """))
            connection.execute(text("""
                CREATE TRIGGER trg_fail_synthetic_review_insert
                BEFORE INSERT ON candidate_fact_review FOR EACH ROW
                EXECUTE FUNCTION fail_synthetic_review_insert()
            """))
        with Session(runtime_engine) as session:
            with pytest.raises(FactReviewConflictError):
                CandidateFactReviewService().review(
                    session, candidate_id=candidate_id, user_id=user_id,
                    fact_id=fact_id, action="correct", new_value="PostgreSQL",
                )
        with Session(migration_engine) as session:
            assert session.query(CandidateFactReview).count() == 0
            assert session.query(CandidateFact).count() == 1
            assert session.get(CandidateFact, fact_id).verification_status == "pending"
    finally:
        runtime_engine.dispose()


def test_review_migration_downgrade_preserves_previous_tables(migrated_postgres_schema):
    engine, config = migrated_postgres_schema
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0005_resume_fact_evidence")
    assert "candidate_fact_review" not in inspect(engine).get_table_names()
    assert "candidate_fact" in inspect(engine).get_table_names()
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0006_candidate_fact_review")
    assert "candidate_fact_review" in inspect(engine).get_table_names()


def test_review_table_has_only_approved_columns_and_restrict_links(migrated_postgres_schema):
    engine, _ = migrated_postgres_schema
    inspector = inspect(engine)
    columns = {item["name"]: item for item in inspector.get_columns("candidate_fact_review")}
    assert set(columns) == {
        "review_id", "fact_id", "reviewed_by_user_id", "resulting_fact_id",
        "action", "previous_value", "new_value", "review_note", "reviewed_at",
    }
    assert {name: str(columns[name]["type"]) for name in columns if name != "reviewed_at"} == {
        "review_id": "UUID", "fact_id": "UUID", "reviewed_by_user_id": "UUID",
        "resulting_fact_id": "UUID", "action": "VARCHAR(16)",
        "previous_value": "JSONB", "new_value": "JSONB",
        "review_note": "TEXT",
    }
    assert columns["reviewed_at"]["type"].timezone is True
    assert all(not columns[name]["nullable"] for name in (
        "review_id", "fact_id", "reviewed_by_user_id", "action", "reviewed_at",
    ))
    assert all(columns[name]["nullable"] for name in (
        "resulting_fact_id", "previous_value", "new_value", "review_note",
    ))
    assert {item["name"] for item in inspector.get_foreign_keys("candidate_fact_review")} == {
        "fk_candidate_fact_review_fact", "fk_candidate_fact_review_user",
        "fk_candidate_fact_review_result",
    }
    assert all(item["options"].get("ondelete") == "RESTRICT"
               for item in inspector.get_foreign_keys("candidate_fact_review"))
    assert {item["name"] for item in inspector.get_indexes("candidate_fact_review")} == {
        "ix_candidate_fact_review_fact_reviewed_at",
        "ix_candidate_fact_review_user_reviewed_at",
        "ix_candidate_fact_review_resulting_fact",
    }
    assert {item["name"] for item in inspector.get_check_constraints("candidate_fact_review")} == {
        "ck_candidate_fact_review_action", "ck_candidate_fact_review_resulting_fact",
    }


def test_prior_master_fact_cannot_be_reviewed_or_used(migrated_postgres_schema):
    migration_engine, config = migrated_postgres_schema
    candidate_id, user_id, fact_id, document_id = _seed_fact(migration_engine)
    with Session(migration_engine) as session:
        original = session.get(CandidateDocument, document_id)
        original.is_current_master = False
        session.flush()
        session.add(_new_document(candidate_id, document_type="master_resume",
                                  is_current_master=True, is_immutable=True))
        session.commit()
    runtime_engine = create_engine(config.attributes["runtime_url"])
    try:
        with Session(runtime_engine) as session:
            assert CandidateFactReviewService.current_facts(
                session, candidate_id=candidate_id, confirmed_only=True,
            ) == ()
            with pytest.raises(FactReviewConflictError):
                CandidateFactReviewService().review(
                    session, candidate_id=candidate_id, user_id=user_id,
                    fact_id=fact_id, action="confirm",
                )
    finally:
        runtime_engine.dispose()
