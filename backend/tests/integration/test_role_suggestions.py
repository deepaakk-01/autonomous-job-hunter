"""Profile freshness and advisory role persistence using isolated PostgreSQL."""
import io
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.agents.role_inference import Outcome
from app.core.config import settings
from app.models import CandidateDocument, CandidateProfile, RoleSuggestion
from app.services.candidate_fact_review import CandidateFactReviewService
from app.services.resume_upload import ResumeUploadService
from app.services.role_suggestions import PersistentRoleInference, current_roles
from app.services.external_execution import Blocker, ExecutionDenied, UsageReceipt
from app.storage.local_filesystem import LocalFilesystemDocumentStorage
from .test_candidate_fact_review import _auth_client, _seed_fact
from .test_candidate_fact_persistence import SyntheticLedger, _synthetic_admission
from .test_identity_profile_migration import _new_document, migrated_postgres_schema  # noqa: F401
from .test_runtime_permissions import runtime_api  # noqa: F401


class LocalModel:
    requires_external_processing = False

    def __init__(self, before_response=lambda: None):
        self.calls = 0
        self.before_response = before_response

    def invoke_structured(self, **kwargs):
        self.calls += 1
        self.before_response()
        assert json.loads(kwargs["user_prompt"])["confirmed_facts"][0]["value"] == "Python"
        return {"roles": [{
            "role_title": "Python Developer",
            "search_terms": ["Python application developer"],
            "confidence": 0.7234,
            "reasoning": "The confirmed Python skill supports this search.",
            "evidence": [{"fact_ref": "F1", "explanation": "The role uses the confirmed Python skill."}],
        }]}


@pytest.fixture
def database(migrated_postgres_schema):
    migrator, config = migrated_postgres_schema
    runtime = create_engine(config.attributes["runtime_url"])
    try:
        yield migrator, runtime
    finally:
        runtime.dispose()


def _version(engine, candidate):
    with Session(engine) as session:
        return session.get(CandidateProfile, candidate).profile_version


def _review(engine, candidate, user, fact, action, new_value=None):
    with Session(engine) as session:
        return CandidateFactReviewService().review(
            session, candidate_id=candidate, user_id=user, fact_id=fact,
            action=action, new_value=new_value,
        )


def _replace(engine, candidate, storage):
    with Session(engine) as session:
        ResumeUploadService(storage=storage).upload_master_resume(
            session, candidate_id=candidate, filename="example.pdf",
            stream=io.BytesIO(b"%PDF-1.7 synthetic replacement"), document_status="uploaded",
        )


def _infer(runtime, candidate, user, model=None, authorized=False):
    return PersistentRoleInference(runtime).run(
        candidate_id=candidate, user_id=user, authorize_external_processing=authorized, local_model=model,
    )


def test_profile_version_changes_for_confirmed_leaves_and_master_only(database, tmp_path):
    migrator, runtime = database
    candidate, user, fact, first_master = _seed_fact(migrator)
    assert _version(runtime, candidate) == 2

    # Force the version trigger to run in a transaction that we then roll back.
    with Session(runtime) as session:
        session.execute(text("SELECT review_candidate_fact(:fact, :actor, 'confirm', NULL, NULL)"),
                        {"fact": fact, "actor": user})
        assert session.get(CandidateProfile, candidate).profile_version == 3
        session.rollback()
    assert _version(runtime, candidate) == 2

    corrected = _review(runtime, candidate, user, fact, "correct", "Python").resulting_fact_id
    assert corrected is not None and _version(runtime, candidate) == 2
    _review(runtime, candidate, user, corrected, "confirm")
    assert _version(runtime, candidate) == 3
    storage = LocalFilesystemDocumentStorage(tmp_path)
    _replace(runtime, candidate, storage)
    assert _version(runtime, candidate) == 4
    with Session(runtime) as session:
        assert session.get(CandidateDocument, first_master).is_current_master is False


def test_concurrent_replacements_serialize_without_losing_version(database, tmp_path):
    migrator, runtime = database
    candidate, _, _, _ = _seed_fact(migrator)
    storage = LocalFilesystemDocumentStorage(tmp_path)
    start = Barrier(2)

    def replace():
        start.wait(timeout=5)
        _replace(runtime, candidate, storage)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(replace), pool.submit(replace)
        first.result(timeout=15)
        second.result(timeout=15)
    assert _version(runtime, candidate) == 4
    with Session(runtime) as session:
        assert session.scalar(select(func.count()).select_from(CandidateDocument).where(
            CandidateDocument.candidate_id == candidate, CandidateDocument.is_current_master.is_(True),
        )) == 1


def test_persistence_reuse_and_stale_history(database, tmp_path):
    migrator, runtime = database
    candidate, user, fact, _ = _seed_fact(migrator)
    _review(runtime, candidate, user, fact, "confirm")
    model = LocalModel()
    result = _infer(runtime, candidate, user, model)
    assert result.outcome == "completed"
    role, = result.roles
    assert role.status == "suggested" and role.confidence == Decimal("0.7234")
    assert role.based_on_profile_version == 3 and role.evidence[0].fact_id == fact
    assert _infer(runtime, candidate, user).roles == result.roles
    assert _infer(runtime, candidate, user, model).outcome == "reused"
    assert model.calls == 1
    _replace(runtime, candidate, LocalFilesystemDocumentStorage(tmp_path))
    with Session(runtime) as session:
        assert current_roles(session, candidate_id=candidate, user_id=user) == ()
        assert session.get(RoleSuggestion, role.role_id) is not None


def test_external_role_dispatch_uses_shared_admission(database, monkeypatch):
    migrator, runtime = database
    candidate, user, fact, _ = _seed_fact(migrator)
    _review(runtime, candidate, user, fact, "confirm")
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    model = LocalModel()
    ledger = SyntheticLedger(Blocker.CONSENT_REQUIRED)
    service = PersistentRoleInference(runtime, admission=_synthetic_admission(model, ledger))
    with pytest.raises(ExecutionDenied) as error:
        service.run(user_id=user, candidate_id=candidate, authorize_external_processing=True)
    assert error.value.blockers == (Blocker.CONSENT_REQUIRED,)
    assert model.calls == 0
    ledger.blocker = None
    result = service.run(user_id=user, candidate_id=candidate, authorize_external_processing=True)
    assert result.outcome == "completed" and result.roles[0].evidence[0].fact_id == fact
    assert model.calls == 1 and ledger.receipts == [UsageReceipt(cost=Decimal("0"))]


def test_profile_change_during_an_attempt_discards_output(database, tmp_path):
    migrator, runtime = database
    candidate, user, fact, _ = _seed_fact(migrator)
    _review(runtime, candidate, user, fact, "confirm")
    model = LocalModel(lambda: _replace(runtime, candidate, LocalFilesystemDocumentStorage(tmp_path)))
    assert _infer(runtime, candidate, user, model).outcome == Outcome.STALE_CONTEXT
    with Session(runtime) as session:
        assert session.scalar(select(func.count()).select_from(RoleSuggestion)) == 0


def test_overlapping_inference_is_admitted_once(database):
    migrator, runtime = database
    candidate, user, fact, _ = _seed_fact(migrator)
    _review(runtime, candidate, user, fact, "confirm")
    started, finish = Event(), Event()

    def hold():
        started.set()
        assert finish.wait(8)

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_infer, runtime, candidate, user, LocalModel(hold))
        try:
            assert started.wait(5)
            assert _infer(runtime, candidate, user, LocalModel()).outcome == "active_inference"
        finally:
            finish.set()
        assert first.result(timeout=12).outcome == "completed"
    assert _infer(runtime, candidate, user).outcome == "reused"


def test_database_guards_and_role_batch_rollback(database):
    migrator, runtime = database
    candidate, user, fact, master = _seed_fact(migrator)
    other, other_user, other_fact, _ = _seed_fact(migrator)
    _review(runtime, candidate, user, fact, "confirm")
    _review(runtime, other, other_user, other_fact, "confirm")

    def row(title, ref, confidence=0.8, terms=None):
        return {
            "role_title": title, "reasoning": "Synthetic evidence.",
            "confidence": confidence, "search_terms": terms if terms is not None else ["Python software"],
            "evidence": [{"fact_id": str(ref), "evidence_reason": "Relevant skill."}],
        }

    call = text("SELECT persist_role_suggestions(:actor, :candidate, :master, 3, CAST(:roles AS jsonb))")
    for batch in (
        [row("Python Engineer", fact), row("Data Analyst", other_fact)],
        [row("Python Engineer", fact, confidence=1.00001)],
        [row("Python Engineer", fact, terms=["Python", " python "])],
    ):
        with pytest.raises(DBAPIError), runtime.begin() as connection:
            connection.execute(call, {"actor": user, "candidate": candidate, "master": master, "roles": json.dumps(batch)})
        with runtime.connect() as connection:
            assert connection.scalar(select(func.count()).select_from(RoleSuggestion)) == 0
    with pytest.raises(DBAPIError), runtime.begin() as connection:
        connection.execute(call, {"actor": other_user, "candidate": candidate, "master": master,
                                  "roles": json.dumps([row("Python Engineer", fact)])})
    for statement in (
        "UPDATE candidate_profile SET profile_version = 1",
        "INSERT INTO role_suggestion DEFAULT VALUES",
        "DELETE FROM role_suggestion_evidence",
    ):
        with pytest.raises(DBAPIError) as error, runtime.begin() as connection:
            connection.execute(text(statement))
        assert error.value.orig.sqlstate == "42501"


def test_http_identity_and_fail_closed_external_admission(runtime_api, monkeypatch):
    client, _, runtime, _ = runtime_api
    account, headers = _auth_client(client, f"roles-{uuid4()}@example.com")
    assert client.get("/api/v1/roles").status_code == 401
    assert client.post("/api/v1/roles/infer", json={}).status_code == 401
    assert client.post("/api/v1/roles/infer", headers=headers, json={"candidate_id": str(uuid4())}).status_code == 422
    assert client.post("/api/v1/roles/infer", headers=headers, json={}).json()["detail"]["code"] == "insufficient_confirmed_facts"
    candidate_id = UUID(account["candidate_profile"]["candidate_id"])
    user_id = UUID(account["user_id"])
    # Seed verified synthetic facts through the existing runtime service.
    with Session(runtime) as session:
        session.add(_new_document(
            candidate_id, document_type="master_resume", is_current_master=True,
            is_immutable=True, mime_type="application/pdf",
        ))
        session.commit()
    from sqlalchemy.orm import sessionmaker
    from .test_candidate_fact_review import SyntheticModel, SyntheticParser
    from app.services.candidate_fact_extraction import CandidateFactExtractionService
    from app.services.candidate_fact_persistence import CandidateFactPersistenceService

    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    with Session(runtime) as session:
        master = session.scalar(select(CandidateDocument.document_id).where(CandidateDocument.candidate_id == candidate_id))
    model = SyntheticModel()
    result = CandidateFactPersistenceService(
        CandidateFactExtractionService(model), parser=SyntheticParser(),
        session_factory=sessionmaker(bind=runtime), admission=_synthetic_admission(model),
    ).process(candidate_id=candidate_id, document_id=master, external_processing_authorized=True)
    python_fact = next(fact for fact in result.facts if fact.fact_value == "Python")
    _review(runtime, candidate_id, user_id, python_fact.fact_id, "confirm")
    denied = client.post("/api/v1/roles/infer", headers=headers, json={})
    assert denied.status_code == 403
    blocked = client.post("/api/v1/roles/infer", headers=headers, json={"external_processing_authorized": True})
    assert blocked.status_code == 503 and "unverifiable_provider_cost" in blocked.json()["detail"]["blockers"]
    persisted = _infer(runtime, candidate_id, user_id, LocalModel())
    assert persisted.outcome == "completed"
    assert client.get("/api/v1/roles", headers=headers).json()["roles"][0]["confidence"] == 0.7234
    assert client.post("/api/v1/roles/infer", headers=headers, json={}).json()["outcome"] == "reused"
    _, other = _auth_client(client, f"other-{uuid4()}@example.com")
    assert client.get("/api/v1/roles", headers=other).json() == {"roles": []}
