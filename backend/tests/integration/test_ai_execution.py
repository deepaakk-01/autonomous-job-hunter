"""Exercise the owner functions through runtime-role connections and isolated PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.api.ai_admission import verified_route_resolver
from app.cli.nontechnical_pdf_smoke_test import synthetic_pdf
from app.core.config import settings
from app.main import app
from app.services.external_execution import Blocker, BoundRoute, ExecutionDenied, ExecutionScope, UsageReceipt
from app.services.postgres_execution import POLICY_VERSION, PostgresExecutionLedger, SettingsConflict, settings_operation
from .test_candidate_fact_review import _auth_client, _seed_fact
from .test_identity_profile_migration import migrated_postgres_schema
from .test_runtime_permissions import runtime_api


@pytest.fixture
def execution_context(migrated_postgres_schema):
    owner, config = migrated_postgres_schema
    runtime = create_engine(config.attributes["runtime_url"])
    candidate, user, _, master = _seed_fact(owner)
    scope = ExecutionScope(user, candidate, master, "resume_extraction")
    sessions = sessionmaker(bind=runtime)
    try:
        yield owner, sessions, scope, PostgresExecutionLedger(sessions)
    finally:
        runtime.dispose()


def _settings(sessions, scope, action="read", **data):
    with sessions.begin() as session:
        return settings_operation(session, scope.user_id, scope.candidate_id, action, data)


def _consent(sessions, scope, action="accept"):
    return _settings(sessions, scope, action, purpose=scope.operation, version=POLICY_VERSION)


def _approve(sessions, scope):
    _settings(sessions, scope, "privacy", allow_profile_processing=True,
              allow_document_storage=True, retention_days=90)
    _consent(sessions, scope)


def _reserve(ledger, scope, ceiling):
    return ledger.reserve(scope, currency="USD", maximum_cost=Decimal(ceiling))


def test_consent_versions_regrant_privacy_and_audit(execution_context):
    owner, sessions, scope, ledger = execution_context
    with pytest.raises(ExecutionDenied) as denied:
        _reserve(ledger, scope, "0")
    assert denied.value.blockers == (Blocker.PRIVACY_RESTRICTED,)
    with pytest.raises(SettingsConflict):
        _settings(sessions, scope, "privacy", allow_profile_processing=True)
    with pytest.raises(SettingsConflict):
        _settings(sessions, scope, "accept", purpose=scope.operation, version="retired-version")
    _approve(sessions, scope)
    first = _consent(sessions, scope)["consents"][scope.operation]
    reservation = _reserve(ledger, scope, "0")
    _consent(sessions, scope, "revoke")
    second = _consent(sessions, scope)["consents"][scope.operation]
    assert second != first
    with pytest.raises(ExecutionDenied) as denied:
        reservation.start_attempt()
    assert denied.value.blockers == (Blocker.CONSENT_REQUIRED,)
    reservation.close()
    _settings(sessions, scope, "privacy", allow_profile_processing=False)
    with pytest.raises(ExecutionDenied):
        _reserve(ledger, scope, "0")
    with Session(owner) as session:
        assert session.scalar(text("SELECT count(*) FROM user_consent WHERE revoked_at IS NOT NULL")) == 1
        assert session.scalar(text("SELECT count(*) FROM audit_log")) == 5
        assert session.scalar(text("SELECT count(*) FROM agent_run")) == 0


def test_paid_and_zero_cost_reservations_use_candidate_wide_budget(execution_context):
    owner, sessions, scope, ledger = execution_context
    _approve(sessions, scope)
    assert Decimal(_settings(sessions, scope)["budget"]["cap"]) == 0
    with pytest.raises(ExecutionDenied) as denied:
        _reserve(ledger, scope, "0.01")
    assert denied.value.blockers == (Blocker.BUDGET_REQUIRED,)
    zero = _reserve(ledger, scope, "0")
    zero.start_attempt()
    zero.finish_attempt(UsageReceipt("synthetic", "free", 100, 20, Decimal("0")))
    zero.close()
    _settings(sessions, scope, "budget", cap="1")

    def admit():
        try:
            return _reserve(ledger, scope, "0.75")
        except ExecutionDenied as exc:
            assert exc.blockers == (Blocker.BUDGET_EXHAUSTED,)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        reservation, = [item for item in pool.map(lambda _: admit(), range(2)) if item is not None]
    with pytest.raises(SettingsConflict):
        _settings(sessions, scope, "budget", cap="0.50")
    reservation.start_attempt()
    reservation.finish_attempt(UsageReceipt("synthetic", "paid", 50, 10, Decimal("0.12345678")))
    reservation.close()
    assert Decimal(_settings(sessions, scope)["budget"]["spent"]) == Decimal("0.123457")
    with Session(owner) as session:
        assert session.scalar(text("SELECT count(*) FROM model_usage_record")) == 2
    with pytest.raises(ExecutionDenied):
        reservation.close()


def test_unknown_cost_rollover_and_operator_reconciliation(execution_context):
    owner, sessions, scope, ledger = execution_context
    _approve(sessions, scope)
    _settings(sessions, scope, "budget", cap="1")
    reservation = _reserve(ledger, scope, "0.80")
    reservation.start_attempt()
    reservation.finish_attempt(UsageReceipt("synthetic", "route", 1, 2))
    reservation.close()
    with owner.begin() as connection:
        connection.execute(text("UPDATE budget_reservation SET created_at = now() - interval '40 days'"))
        connection.execute(text("UPDATE budget_setting SET period_start = period_start - 40, period_end = period_end - 40"))
        attempt = connection.scalar(text("SELECT agent_run_id FROM agent_run"))
        assert connection.scalar(text("SELECT count(*) FROM model_usage_record")) == 0
    assert Decimal(_settings(sessions, scope)["budget"]["outstanding"]) == Decimal("0.80")
    with pytest.raises(ExecutionDenied):
        _reserve(ledger, scope, "0.21")
    receipt = UsageReceipt("synthetic", "route", 1, 2, Decimal("0.12"))
    with pytest.raises(DBAPIError):
        ledger.reconcile(scope, reservation.reservation_id, attempt, receipt)
    operator = PostgresExecutionLedger(sessionmaker(bind=owner))
    operator.reconcile(scope, reservation.reservation_id, attempt, receipt)
    operator.settle(scope, reservation.reservation_id)
    budget = _settings(sessions, scope)["budget"]
    assert Decimal(budget["outstanding"]) == 0 and Decimal(budget["spent"]) == Decimal("0.12")


def test_ceiling_violation_freezes_execution_and_runtime_cannot_rewrite_history(execution_context):
    owner, sessions, scope, ledger = execution_context
    _approve(sessions, scope)
    _settings(sessions, scope, "budget", cap="1")
    reservation = _reserve(ledger, scope, "0.10")
    reservation.start_attempt()
    reservation.finish_attempt(UsageReceipt("synthetic", "route", 1, 2, Decimal("0.20"), ceiling_breached=True))
    reservation.close()
    assert Decimal(_settings(sessions, scope)["budget"]["outstanding"]) == Decimal("0.20")
    with pytest.raises(ExecutionDenied) as denied:
        _reserve(ledger, scope, "0")
    assert denied.value.blockers == (Blocker.COST_UNVERIFIABLE,)
    for sql in ("DELETE FROM audit_log", "UPDATE model_usage_record SET cost=0", "UPDATE budget_setting SET budget_cap=1000"):
        with pytest.raises(DBAPIError), sessions.begin() as session:
            session.execute(text(sql))
    with pytest.raises(DBAPIError):
        _settings(sessions, ExecutionScope(uuid4(), scope.candidate_id, scope.document_id, scope.operation))


def test_authenticated_settings_and_denied_ordinary_extraction(runtime_api, monkeypatch):
    client, sessions, _, _ = runtime_api
    account, headers = _auth_client(client, f"ledger-{uuid4()}@example.com")
    _, other = _auth_client(client, f"ledger-other-{uuid4()}@example.com")
    settings_url = "/api/v1/ai/settings"
    assert client.get(settings_url).status_code == 401
    assert client.put(f"{settings_url}/privacy", headers=headers, json={"allow_profile_processing": True}).status_code == 409
    assert client.put(f"{settings_url}/privacy", headers=headers, json={
        "allow_profile_processing": True, "allow_document_storage": True, "retention_days": 90,
    }).status_code == 200
    assert client.put(f"{settings_url}/consent/resume_extraction", headers=headers, json={
        "version": POLICY_VERSION, "accepted": True,
    }).status_code == 200
    assert client.get(settings_url, headers=other).json()["purposes"]["resume_extraction"]["accepted"] is False
    assert client.put(f"{settings_url}/budget", headers=headers, json={"cap": "1.00"}).status_code == 200
    upload = client.post("/api/v1/documents/resume", headers=headers,
                         files={"file": ("synthetic.pdf", b"%PDF-1.7 synthetic", "application/pdf")})
    assert upload.status_code == 201
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)
    response = client.post("/api/v1/onboarding/process", headers=headers, json={"external_processing_authorized": True})
    assert response.status_code == 503 and response.json()["detail"]["blockers"] == ["unverifiable_provider_cost"]
    assert client.get("/api/v1/onboarding/processing", headers=headers).json() is None
    with sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM resume_parse_run")) == 0
    assert account["candidate_profile"]["candidate_id"]


def test_all_three_http_paths_use_durable_admission(runtime_api, monkeypatch):
    client, _, _, _ = runtime_api
    _, headers = _auth_client(client, f"ai-e2e-{uuid4()}@example.com")
    url = "/api/v1/ai/settings"
    auth = {"external_processing_authorized": True}
    monkeypatch.setattr(settings, "llm_external_processing_enabled", True)

    class Model:
        requires_external_processing = True

        def __init__(self):
            self.responses = iter((
                {"facts": []},
                {"facts": [{"fact_type": "education", "fact_value": {"summary": "Diploma in Computer Applications", "details": []},
                            "evidence": [{"segment_id": "segment-000001", "quote": "Diploma in Computer Applications"}]}]},
                {"roles": [{"role_title": "Computer Support Assistant", "search_terms": ["computer support assistant"],
                            "confidence": 0.7, "reasoning": "The candidate confirmed a computer applications diploma.",
                            "evidence": [{"fact_ref": "F1", "explanation": "The diploma relates to computer applications."}]}]},
            ))
            self.calls = 0

        def invoke_structured(self, **_kwargs):
            self.calls += 1
            return next(self.responses)

    model = Model()
    app.dependency_overrides[verified_route_resolver] = lambda: lambda *_: BoundRoute(
        "USD", Decimal("0"), model, lambda: UsageReceipt("synthetic", "fixed", 20, 10, Decimal("0")),
    )
    assert client.post("/api/v1/documents/resume", headers=headers,
                       files={"file": ("synthetic.pdf", synthetic_pdf(), "application/pdf")}).status_code == 201
    denied = client.post("/api/v1/onboarding/process", headers=headers, json=auth)
    assert denied.status_code == 503 and denied.json()["detail"]["blockers"] == ["profile_processing_restricted"]
    assert model.calls == 0
    assert client.put(f"{url}/privacy", headers=headers, json={
        "allow_profile_processing": True, "allow_document_storage": True, "retention_days": 90,
    }).status_code == 200
    for purpose in ("resume_extraction", "role_inference"):
        assert client.put(f"{url}/consent/{purpose}", headers=headers, json={
            "version": POLICY_VERSION, "accepted": True,
        }).status_code == 200
    first = client.post("/api/v1/onboarding/process", headers=headers, json=auth)
    assert first.status_code == 200 and first.json()["fact_count"] == 0
    retry = client.post("/api/v1/onboarding/process/retry-empty", headers=headers,
                        json={**auth, "parse_run_id": first.json()["parse_run_id"]})
    assert retry.status_code == 200 and retry.json()["fact_count"] == 1
    assert retry.json()["parse_run_id"] != first.json()["parse_run_id"]
    fact, = client.get("/api/v1/onboarding/facts", headers=headers).json()["facts"]
    assert client.post(f"/api/v1/onboarding/facts/{fact['fact_id']}/review", headers=headers,
                       json={"action": "confirm"}).status_code == 201
    roles = client.post("/api/v1/roles/infer", headers=headers, json=auth)
    assert roles.status_code == 200 and roles.json()["roles"][0]["evidence"][0]["fact_id"] == fact["fact_id"]
    assert client.get(url, headers=headers).json()["budget"]["unresolved_reservations"] == 0
    assert model.calls == 3

def test_saved_document_storage_can_be_allowed_and_restricted(execution_context):
    owner, sessions, scope, ledger = execution_context
    _settings(sessions, scope, "privacy", allow_profile_processing=True,
              allow_document_storage=False, retention_days=1)
    consent = _consent(sessions, scope)["consents"][scope.operation]

    with pytest.raises(ExecutionDenied) as denied:
        _reserve(ledger, scope, "0")
    assert denied.value.blockers == (Blocker.PRIVACY_RESTRICTED,)

    with pytest.raises(SettingsConflict):
        _settings(sessions, scope, "privacy", allow_profile_processing=True, allow_document_storage="true")
    settings = _settings(sessions, scope, "privacy", allow_profile_processing=True, allow_document_storage=True)
    assert settings["privacy"] == {"allow_profile_processing": True, "allow_document_storage": True, "retention_days": 1}
    assert settings["consents"][scope.operation] == consent
    assert Decimal(settings["budget"]["cap"]) == 0
    reservation = _reserve(ledger, scope, "0")

    assert _settings(sessions, scope, "privacy", allow_profile_processing=True)["privacy"]["allow_document_storage"]
    _settings(sessions, scope, "privacy", allow_profile_processing=True, allow_document_storage=False)
    assert not _settings(sessions, scope)["privacy"]["allow_document_storage"]
    with pytest.raises(ExecutionDenied) as denied:
        reservation.start_attempt()
    assert denied.value.blockers == (Blocker.PRIVACY_RESTRICTED,)
    reservation.close()
    with Session(owner) as session:
        assert session.scalar(text("SELECT count(*) FROM audit_log WHERE action_type='ai_privacy_updated'")) == 3
