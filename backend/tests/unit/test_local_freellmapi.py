import hashlib
import sqlite3
from contextlib import closing
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.api import ai_admission
from app.api.v1.endpoints import ai_settings
from app.core.config import Settings
from app.llm import local_freellmapi as local
from app.services.external_execution import (
    Blocker, ExecutionDenied, ExecutionLimits, ExecutionScope, ExternalExecutionAdmission, UsageReceipt,
)

LIMITS = ExecutionLimits(1, 100_000, 4096)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path, archive = tmp_path / "freeapi.db", tmp_path / "app.asar"
    archive.write_bytes(b"test desktop archive")
    monkeypatch.setattr(local, "_desktop_paths", lambda: (path, archive))
    monkeypatch.setattr(local, "DESKTOP_ARCHIVE_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(local, "_live_catalog_available", lambda _: True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE settings (key, value);
            CREATE TABLE profiles (id, name, auto_include_new_models, routing_strategy);
            CREATE TABLE models (id, platform, model_id, source, endpoint_scope, key_id, enabled);
            CREATE TABLE profile_models (profile_id, model_db_id, enabled, priority);
            CREATE TABLE api_keys (platform, enabled, encrypted_key, base_url, proxy_encrypted, model_scope_json);
            INSERT INTO settings VALUES ('unified_api_key', 'test-unified-token');
            INSERT INTO profiles VALUES (2, 'ajh-free', 0, NULL);
            INSERT INTO api_keys VALUES ('groq', 1, 'ciphertext', NULL, NULL, NULL);
        """)
        for index, name in enumerate(sorted(local.MODELS), 1):
            db.execute("INSERT INTO models VALUES (?, 'groq', ?, 'catalog', '', NULL, 1)", (index, name))
            db.execute("INSERT INTO profile_models VALUES (2, ?, 1, ?)", (index, index))
    return Settings(
        _env_file=None, app_environment="local_development", llm_api_key="test-unified-token",
        llm_provider="openai_compatible", llm_provider_base_url=local.ENDPOINT, llm_model_id="auto:ajh-free",
        ai_local_freellmapi_acknowledge_risk=True, ai_local_freellmapi_privacy_confirmed=True,
        ai_local_freellmapi_groq_key_sha256=hashlib.sha256(b"ciphertext").hexdigest(),
    ), path


@pytest.mark.parametrize("change", [
    {"app_environment": "production"}, {"llm_model_id": "auto"},
    {"ai_local_freellmapi_acknowledge_risk": False}, {"ai_local_freellmapi_privacy_confirmed": False},
    {"llm_provider_base_url": "https://other.example/v1"},
])
def test_explicit_local_policy_required(setup, change):
    config, _ = setup
    updated = Settings.model_validate(config.model_dump() | change)
    assert local.bind_local_route(updated, LIMITS) is None


@pytest.mark.parametrize("sql", [
    "DELETE FROM profile_models", "UPDATE profiles SET auto_include_new_models = 1",
    "UPDATE models SET platform = 'other' WHERE id = 1",
    "UPDATE models SET model_id = 'paid' WHERE id = 1",
    "UPDATE models SET endpoint_scope = 'custom' WHERE id = 1",
    "UPDATE api_keys SET encrypted_key = 'changed'",
    "INSERT INTO api_keys SELECT * FROM api_keys",
])
def test_changed_route_does_not_dispatch(setup, sql, monkeypatch):
    config, path = setup
    calls = []

    class Model:
        def __init__(self, *args, **kwargs):
            pass

        def invoke_structured(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(local, "OpenAICompatibleStructuredModel", Model)
    bound = local.bind_local_route(config, LIMITS)
    assert bound is not None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)
    assert local.bind_local_route(config, LIMITS) is None
    with pytest.raises(ExecutionDenied) as error:
        bound.model.invoke_structured()
    assert error.value.blockers == (Blocker.COST_UNVERIFIABLE,)
    assert not calls


@pytest.mark.parametrize("trail", ["groq/openai/gpt-oss-20b key1=rate_limited", "other/paid key1=rate_limited", None])
def test_matching_response_has_unknown_actual_charge(setup, trail, monkeypatch):
    config, _ = setup

    class Model:
        last_routed_model = "openai/gpt-oss-120b"
        last_routed_via = "groq/openai/gpt-oss-120b"
        last_cache_status = "OFF"
        last_fallback_attempts = "1"
        last_fallback_trail = trail
        last_token_usage = {"input_tokens": 24}

        def __init__(self, *args, **kwargs):
            assert kwargs == {"strict_network": True, "no_store": True}

    monkeypatch.setattr(local, "OpenAICompatibleStructuredModel", Model)
    assert local.bind_local_route(config, ExecutionLimits(2, 100_000, 4096)) is None
    bound = local.bind_local_route(config, LIMITS)
    assert bound.maximum_per_attempt == Decimal(0)
    assert bound.billing_basis == "operator_verified_free_tier"
    if trail and trail.startswith("groq/"):
        assert bound.receipt() == UsageReceipt("groq", "openai/gpt-oss-120b", 24)
    else:
        assert bound.receipt() == UsageReceipt(ceiling_breached=True)


def test_qualified_pin_works_without_chain_and_rejects_other_models(setup, monkeypatch):
    config, path = setup
    config.llm_model_id = local.PINNED_ROUTE
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM profile_models")

    class Model:
        received_verified_transport_metadata = True
        last_routed_model = local.PINNED_MODEL
        last_routed_via = f"groq/{local.PINNED_MODEL}"
        last_cache_status = "OFF"
        last_fallback_attempts = None
        last_fallback_trail = None
        last_token_usage = {"input_tokens": 10, "output_tokens": 5}

        def __init__(self, config, **kwargs):
            assert config.llm_model_id == local.PINNED_ROUTE

    monkeypatch.setattr(local, "OpenAICompatibleStructuredModel", Model)
    bound = local.bind_local_route(config, LIMITS)
    assert bound is not None
    assert bound.model.received_verified_transport_metadata is True
    assert bound.receipt() == UsageReceipt("groq", local.PINNED_MODEL, 10, 5)
    Model.last_routed_model = "openai/gpt-oss-20b"
    Model.last_routed_via = "groq/openai/gpt-oss-20b"
    assert bound.receipt() == UsageReceipt(ceiling_breached=True)

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE models SET enabled=0 WHERE model_id=?", (local.PINNED_MODEL,))
    with pytest.raises(ExecutionDenied):
        bound.model.invoke_structured()
    assert local.bind_local_route(config, LIMITS) is None


def test_bare_model_id_is_not_a_provider_pin(setup):
    config, _ = setup
    config.llm_model_id = local.PINNED_MODEL
    assert local.bind_local_route(config, LIMITS) is None


@pytest.mark.parametrize("matches", [False, True])
def test_settings_and_execution_share_pinned_key_check(setup, monkeypatch, caplog, matches):
    config, _ = setup
    config.llm_model_id = local.PINNED_ROUTE
    config.llm_max_retries = 0
    config.llm_external_processing_enabled = True
    if not matches:
        config = Settings.model_validate(config.model_dump() | {"llm_api_key": "stale-test-key"})
    monkeypatch.setattr(ai_admission, "settings", config)
    monkeypatch.setattr(ai_settings, "settings", config)
    monkeypatch.setattr(ai_settings, "_operation", lambda *_: {
        "privacy": {"allow_profile_processing": True, "allow_document_storage": True},
        "consents": set(ai_settings.DISCLOSURES),
        "budget": {"cap": "0.00", "spent": "0.00", "outstanding": "0.00"},
        "route_frozen": False,
    })
    user_id, candidate_id, document_id = uuid4(), uuid4(), uuid4()
    identity = SimpleNamespace(user=SimpleNamespace(user_id=user_id),
                               candidate_profile=SimpleNamespace(candidate_id=candidate_id))
    session = Mock()
    session.scalar.return_value = document_id
    ledger = Mock()
    admission = ExternalExecutionAdmission(config=config, ledger=ledger,
                                           resolve_route=ai_admission.verified_route_resolver())
    caplog.set_level("DEBUG", logger=local.__name__)
    purposes = ai_settings.read_settings(identity, session, admission)["purposes"]
    scope = ExecutionScope(user_id, candidate_id, document_id, "resume_extraction")
    if matches:
        assert all(not item["blockers"] and item["route_billing_basis"] == "operator_verified_free_tier"
                   for item in purposes.values())
        with admission.admit(scope, authorized=True):
            ledger.reserve.assert_called_once_with(scope, currency="USD", maximum_cost=Decimal(0))
    else:
        assert all(item["blockers"] == [Blocker.COST_UNVERIFIABLE] and item["route_billing_basis"] is None
                   for item in purposes.values())
        with pytest.raises(ExecutionDenied), admission.admit(scope, authorized=True):
            pytest.fail("A mismatched key must fail admission")
        ledger.reserve.assert_not_called()
        assert "unified_key_mismatch" in caplog.text
        assert "stale-test-key" not in caplog.text and "test-unified-token" not in caplog.text
