"""PostgreSQL-only persistence, provenance, and runtime-permission checks."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event, Thread
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.endpoints.onboarding import get_processing_service_factory
from app.core.config import Settings, settings
from app.main import app
from app.models import CandidateDocument, CandidateFact, FactEvidence, ResumeParseRun
from app.schemas.candidate_facts import CandidateFactExtractionResult, CandidateFactProposal, FactEvidence as EvidenceProposal
from app.services.candidate_fact_persistence import (
    CandidateFactPersistenceService, ProcessingAdmissionError, ProcessingAlreadyActiveError,
    RecoveryFactHistoryError,
)
from app.services.candidate_fact_extraction import CandidateFactExtractionService
from app.services.external_execution import Blocker, BoundRoute, ExecutionDenied, ExternalExecutionAdmission, UsageReceipt
from app.services.resume_parsing import ParsedResume, SourceLocation, SourceSegment
from .test_identity_profile_migration import _new_candidate, _new_document, migrated_postgres_schema
from .test_candidate_fact_review import _auth_client
from .test_runtime_permissions import runtime_api


class Parser:
    def __init__(self, document_id: UUID, file_hash: str):
        self.document_id = document_id
        self.file_hash = file_hash

    def parse_document(self, _session, *, candidate_id, document_id):
        assert document_id == self.document_id
        return ParsedResume(document_id, self.file_hash, "pdf", "Python",
                            (SourceSegment("Python", SourceLocation(kind="pdf_page", page_number=1)),), _pypdf_id())


def _pypdf_id():
    from pypdf import __version__
    return f"pypdf/{__version__}"


class Extractor:
    def __init__(self, result):
        self.result = result

    def extract(self, _parsed, *, external_processing_authorized, admitted_model=None):
        assert external_processing_authorized
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _result(document_id: UUID, file_hash: str, *, fact_count: int = 1):
    facts = tuple(
        CandidateFactProposal(
            fact_type="technical_skill", fact_value=f"Python {index}",
            evidence=(EvidenceProposal(
                segment_id="segment-000001", document_id=document_id,
                source_file_hash=file_hash, quote="Python",
                source_location={"kind": "pdf_page", "page_number": 1},
            ),),
        ) for index in range(fact_count)
    )
    return CandidateFactExtractionResult(
        document_id=document_id, source_file_hash=file_hash,
        parser_id=_pypdf_id(), facts=facts,
    )


@pytest.fixture
def persistence_context(migrated_postgres_schema):
    migration_engine, config = migrated_postgres_schema
    candidate = _new_candidate(f"persistence-{uuid4()}@example.test")
    with Session(migration_engine) as session:
        session.add(candidate)
        session.flush()
        candidate_id = candidate.candidate_id
        document = _new_document(candidate_id, document_type="master_resume", is_current_master=True, is_immutable=True, mime_type="application/pdf")
        document.file_hash = "a" * 64
        session.add(document)
        session.commit()
        document_id = document.document_id
    runtime_engine = create_engine(config.attributes["runtime_url"])
    try:
        yield migration_engine, runtime_engine, candidate_id, document_id
    finally:
        runtime_engine.dispose()


def _service(runtime_engine, document_id, result, **kwargs):
    return CandidateFactPersistenceService(
        Extractor(result), parser=Parser(document_id, "a" * 64),
        session_factory=sessionmaker(bind=runtime_engine),
        admission=kwargs.pop("admission", _synthetic_admission()), **kwargs,
    )


def _seed_empty(runtime, candidate_id, document_id):
    return _service(runtime, document_id, _result(document_id, "a" * 64, fact_count=0)).process(
        candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True,
    ).parse_run_id


class RecoveryModel:
    requires_external_processing = True

    def __init__(self):
        self.calls = 0

    def invoke_structured(self, **_kwargs):
        self.calls += 1
        return {"facts": [{
            "fact_type": "technical_skill", "fact_value": "Python",
            "evidence": [{"segment_id": "segment-000001", "quote": "Python"}],
        }]}


class SyntheticLedger:
    def __init__(self, blocker=None):
        self.blocker = blocker
        self.receipts = []

    def reserve(self, _scope, *, currency, maximum_cost):
        assert currency == "USD" and maximum_cost == 0
        if self.blocker:
            raise ExecutionDenied(self.blocker)
        return self

    def authorize(self):
        pass

    def start_attempt(self):
        pass

    def finish_attempt(self, receipt):
        self.receipts.append(receipt)

    def close(self):
        pass


def _synthetic_admission(model=None, ledger=None):
    config = Settings(_env_file=None, llm_external_processing_enabled=True)
    return ExternalExecutionAdmission(
        config=config, ledger=ledger if ledger is not None else SyntheticLedger(),
        resolve_route=lambda *_: BoundRoute(
            "USD", Decimal("0"), model if model is not None else RecoveryModel(),
            lambda: UsageReceipt(cost=Decimal("0")),
        ),
    )


def test_explicit_empty_retry_preserves_history_and_default_reuse(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    original = _seed_empty(runtime, candidate_id, document_id)
    keys = {"candidate_id": candidate_id, "document_id": document_id, "external_processing_authorized": True}
    empty = _service(runtime, document_id, _result(document_id, "a" * 64, fact_count=0),
                     admission=_synthetic_admission())
    assert empty.process(**keys).parse_run_id == original
    second = empty.process(**keys, retry_empty_run_id=original)
    assert second.parse_run_id != original and not second.facts and not second.reused
    with pytest.raises(ProcessingAdmissionError):
        empty.process(**keys, retry_empty_run_id=original)
    populated = _service(runtime, document_id, _result(document_id, "a" * 64),
                          admission=_synthetic_admission())
    third = populated.process(**keys, retry_empty_run_id=second.parse_run_id)
    assert third.facts[0].verification_status == "pending"
    assert populated.process(**keys).parse_run_id == third.parse_run_id
    with pytest.raises(RecoveryFactHistoryError):
        populated.process(**keys, retry_empty_run_id=second.parse_run_id)
    with Session(migration) as session:
        assert session.get(ResumeParseRun, original).status == "completed"
        assert session.query(ResumeParseRun).count() == 3
        assert session.query(FactEvidence).count() == 1


def test_recovery_requires_ownership_and_admission(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    original = _seed_empty(runtime, candidate_id, document_id)
    service = _service(runtime, document_id, AssertionError("must not invoke extraction"), admission=ExternalExecutionAdmission())
    with pytest.raises(ExecutionDenied):
        service.process(candidate_id=candidate_id, document_id=document_id,
                        retry_empty_run_id=original, external_processing_authorized=True)
    with pytest.raises(ProcessingAdmissionError):
        service.process(candidate_id=uuid4(), document_id=document_id,
                        retry_empty_run_id=original, external_processing_authorized=True)
    with Session(migration) as session:
        assert session.query(ResumeParseRun).count() == 1


def test_recovery_http_authorization_and_eligibility(runtime_api, monkeypatch):
    client, sessions, runtime, _ = runtime_api
    account, headers = _auth_client(client, f"recovery-{uuid4()}@example.com")
    _, other_headers = _auth_client(client, f"other-{uuid4()}@example.com")
    candidate_id = UUID(account["candidate_profile"]["candidate_id"])
    document = _new_document(candidate_id, document_type="master_resume", is_current_master=True,
                             is_immutable=True, mime_type="application/pdf")
    document.file_hash = "a" * 64
    document_id = document.document_id
    with sessions.begin() as session:
        session.add(document)
    original = _seed_empty(runtime, candidate_id, document_id)
    route = "/api/v1/onboarding/process/retry-empty"
    payload = {"parse_run_id": str(original), "external_processing_authorized": True}
    monkeypatch.setattr(settings, "llm_external_processing_enabled", False)
    assert client.post(route, headers=headers, json=payload).status_code == 403
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    assert client.post(route, headers=headers, json={"parse_run_id": str(original)}).status_code == 403
    assert client.post(route, json=payload).status_code == 401
    assert client.post(route, headers=other_headers, json=payload).status_code == 409
    assert client.get("/api/v1/onboarding/processing", headers=headers).json()["retry_empty_run_id"] == str(original)
    # A configured extractor alone does not admit live recovery.
    app.dependency_overrides[get_processing_service_factory] = lambda: lambda: _service(
        runtime, document_id, AssertionError("provider must not be called"), admission=ExternalExecutionAdmission(),
    )
    denied = client.post(route, headers=headers, json=payload)
    assert denied.status_code == 503
    assert denied.json()["detail"]["code"] == "resume_recovery_admission_unavailable"
    model = RecoveryModel()
    ledger = SyntheticLedger(Blocker.BUDGET_EXHAUSTED)
    app.dependency_overrides[get_processing_service_factory] = lambda: lambda: CandidateFactPersistenceService(
        CandidateFactExtractionService(model), parser=Parser(document_id, "a" * 64),
        session_factory=sessions, admission=_synthetic_admission(model, ledger),
    )
    denied = client.post(route, headers=headers, json=payload)
    assert denied.status_code == 503 and "budget_exhausted" in denied.json()["detail"]["blockers"]
    assert model.calls == 0
    with sessions() as session:
        assert session.query(ResumeParseRun).count() == 1
    ledger.blocker = None
    response = client.post(route, headers=headers, json=payload)
    assert response.status_code == 200
    assert response.json()["parse_run_id"] != str(original)
    assert response.json()["fact_count"] == 1 and response.json()["reused"] is False
    assert model.calls == 1 and ledger.receipts == [UsageReceipt(cost=Decimal("0"))]
    assert client.get("/api/v1/onboarding/processing", headers=headers).json()["retry_empty_run_id"] is None
    denied = client.post(route, headers=headers, json=payload)
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "resume_fact_history_exists"


def test_success_duplicate_and_pending_history(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    service = _service(runtime, document_id, _result(document_id, "a" * 64))
    first = service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True)
    second = service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True)
    assert first.status == second.status == "completed"
    assert not first.reused and second.reused
    assert first.parse_run_id == second.parse_run_id
    assert len(first.facts) == 1 and first.facts[0].verification_status == "pending"
    with Session(migration) as session:
        assert session.query(ResumeParseRun).count() == 1
        assert session.query(CandidateFact).count() == 1
        evidence = session.query(FactEvidence).one()
        assert evidence.document_id == document_id
        assert evidence.page_number == 1
        assert evidence.evidence_type == "resume_excerpt"
        assert evidence.excerpt == "Python"


def test_zero_fact_completion_and_failed_retry(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    failing = _service(runtime, document_id, RuntimeError("sensitive simulated failure"))
    with pytest.raises(RuntimeError):
        failing.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True)
    succeeding = _service(runtime, document_id, _result(document_id, "a" * 64, fact_count=0))
    final = succeeding.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True)
    assert final.status == "completed" and final.facts == ()
    with Session(migration) as session:
        attempts = session.scalars(select(ResumeParseRun).order_by(ResumeParseRun.started_at)).all()
        assert {r.status for r in attempts} == {"failed", "completed"}
        assert len({r.parse_run_id for r in attempts}) == 2
        assert all(r.completed_at is not None for r in attempts)
        assert all(r.error_message is None for r in attempts)


def test_stale_recovery_and_terminal_protection(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    with Session(migration) as session:
        stale = ResumeParseRun(document_id=document_id, parser_version=_pypdf_id(), status="started", started_at=datetime.now(UTC) - timedelta(hours=1))
        session.add(stale)
        session.commit()
        stale_id = stale.parse_run_id
    service = _service(runtime, document_id, _result(document_id, "a" * 64, fact_count=0))
    assert service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True).status == "completed"
    with Session(migration) as session:
        old = session.get(ResumeParseRun, stale_id)
        assert old.status == "interrupted" and old.completed_at is not None
        old.status = "completed"
        with pytest.raises(DBAPIError):
            session.commit()


@pytest.mark.parametrize("recovery", [False, True])
def test_concurrent_admission_rejects_second_active_attempt(persistence_context, recovery):
    _, runtime, candidate_id, document_id = persistence_context
    entered, release = Event(), Event()
    class BlockingExtractor(Extractor):
        def extract(self, parsed, *, external_processing_authorized, admitted_model=None):
            entered.set()
            assert release.wait(10)
            return super().extract(parsed, external_processing_authorized=external_processing_authorized)
    retry_id = _seed_empty(runtime, candidate_id, document_id) if recovery else None
    service = _service(runtime, document_id, _result(document_id, "a" * 64),
                       admission=_synthetic_admission())
    service._extractor = BlockingExtractor(_result(document_id, "a" * 64))
    errors = []
    thread = Thread(target=lambda: errors.append(service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True, retry_empty_run_id=retry_id)), daemon=True)
    thread.start()
    try:
        assert entered.wait(10)
        with pytest.raises(ProcessingAlreadyActiveError):
            service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True, retry_empty_run_id=retry_id)
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive() and len(errors) == 1


@pytest.mark.parametrize("recovery", [False, True])
def test_master_replacement_interrupts_without_facts(persistence_context, recovery):
    migration, runtime, candidate_id, document_id = persistence_context
    class ReplacingExtractor(Extractor):
        def extract(self, parsed, *, external_processing_authorized, admitted_model=None):
            with Session(migration) as session:
                document = session.get(CandidateDocument, document_id)
                document.is_current_master = False
                session.commit()
            return super().extract(parsed, external_processing_authorized=external_processing_authorized)
    retry_id = _seed_empty(runtime, candidate_id, document_id) if recovery else None
    service = _service(runtime, document_id, _result(document_id, "a" * 64),
                       admission=_synthetic_admission())
    service._extractor = ReplacingExtractor(_result(document_id, "a" * 64))
    result = service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True, retry_empty_run_id=retry_id)
    assert result.status == "interrupted" and not result.facts
    with Session(migration) as session:
        assert session.query(CandidateFact).count() == 0
        assert session.query(FactEvidence).count() == 0


@pytest.mark.parametrize("recovery", [False, True])
def test_final_transaction_rolls_back_facts_and_evidence(persistence_context, recovery):
    migration, runtime, candidate_id, document_id = persistence_context
    retry_id = _seed_empty(runtime, candidate_id, document_id) if recovery else None
    service = _service(runtime, document_id, _result(document_id, "a" * 64, fact_count=2),
                       admission=_synthetic_admission())
    seen = 0

    def fail_second_evidence(_connection, _cursor, statement, _parameters, _context, _executemany):
        nonlocal seen
        if statement.startswith("INSERT INTO fact_evidence"):
            seen += 1
            if seen == 2:
                raise RuntimeError("simulated final persistence failure")

    event.listen(runtime, "before_cursor_execute", fail_second_evidence)
    try:
        with pytest.raises(RuntimeError, match="simulated final persistence failure"):
            service.process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True, retry_empty_run_id=retry_id)
    finally:
        event.remove(runtime, "before_cursor_execute", fail_second_evidence)
    with Session(migration) as session:
        assert session.query(CandidateFact).count() == 0
        assert session.query(FactEvidence).count() == 0
        run = session.query(ResumeParseRun).filter_by(status="failed").one()
        assert run.status == "failed" and run.completed_at is not None
        if recovery:
            assert session.get(ResumeParseRun, retry_id).status == "completed"


def test_database_ownership_provenance_history_and_runtime_grants(persistence_context):
    migration, runtime, candidate_id, document_id = persistence_context
    _service(runtime, document_id, _result(document_id, "a" * 64)).process(candidate_id=candidate_id, document_id=document_id, external_processing_authorized=True)
    with Session(migration) as session:
        fact = session.query(CandidateFact).one()
        evidence = session.query(FactEvidence).one()
        run = session.query(ResumeParseRun).one()
        fact_id, evidence_id, run_id = fact.fact_id, evidence.evidence_id, run.parse_run_id
        other = _new_candidate(f"other-{uuid4()}@example.test")
        session.add(other)
        session.flush()
        other_id = other.candidate_id
        other_doc = _new_document(other_id, document_type="master_resume", is_current_master=True, is_immutable=True)
        session.add(other_doc)
        session.flush()
        other_run = ResumeParseRun(document_id=other_doc.document_id, parser_version=_pypdf_id(), status="started")
        session.add(other_run)
        session.commit()
        other_document_id = other_doc.document_id
        other_run_id = other_run.parse_run_id
    bad_statements = (
        ("INSERT INTO resume_parse_run (document_id, parser_version, status) VALUES (:document, 'pypdf/test', 'completed')", {"document": document_id}),
        ("INSERT INTO candidate_fact (candidate_id, parse_run_id, fact_type, fact_value, verification_status) VALUES (:candidate, :other_run, 'technical_skill', '\"bad\"'::jsonb, 'pending')", {"candidate": candidate_id, "other_run": other_run_id}),
        ("INSERT INTO fact_evidence (fact_id, document_id, evidence_type) VALUES (:fact, :other_doc, 'resume_excerpt')", {"fact": fact_id, "other_doc": other_document_id}),
        ("UPDATE candidate_fact SET fact_value = '\"tampered\"'::jsonb WHERE fact_id = :fact", {"fact": fact_id}),
        ("DELETE FROM fact_evidence WHERE evidence_id = :evidence", {"evidence": evidence_id}),
        ("UPDATE resume_parse_run SET status = 'started' WHERE parse_run_id = :run", {"run": run_id}),
        ("INSERT INTO fact_evidence (fact_id, document_id, evidence_type) VALUES (:fact, :document, 'resume_excerpt')", {"fact": fact_id, "document": document_id}),
        ("TRUNCATE candidate_fact", {}),
    )
    for statement, params in bad_statements:
        with runtime.connect() as connection:
            with pytest.raises(DBAPIError):
                with connection.begin():
                    connection.execute(text(statement), params)
    with runtime.connect() as connection:
        assert connection.scalar(text("SELECT has_column_privilege(current_user, 'candidate_fact', 'fact_value', 'UPDATE')")) is False
        assert connection.scalar(text("SELECT has_table_privilege(current_user, 'fact_evidence', 'DELETE')")) is False
        assert connection.scalar(text("SELECT has_column_privilege(current_user, 'resume_parse_run', 'status', 'UPDATE')")) is True
        assert connection.scalar(text("SELECT has_column_privilege(current_user, 'resume_parse_run', 'error_message', 'UPDATE')")) is False


def test_migration_schema_matches_models(persistence_context):
    migration, _, _, _ = persistence_context
    inspector = inspect(migration)
    for table in ("resume_parse_run", "candidate_fact", "fact_evidence"):
        assert table in inspector.get_table_names()
        assert inspector.get_pk_constraint(table)["constrained_columns"]
        assert all(fk["options"].get("ondelete") == "RESTRICT" for fk in inspector.get_foreign_keys(table))
