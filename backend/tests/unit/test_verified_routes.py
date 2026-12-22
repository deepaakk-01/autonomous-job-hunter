import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.llm.verified_routes import bind_verified_route
from app.schemas.candidate_facts import ModelExtraction
from app.services.external_execution import Blocker, ExecutionDenied, ExecutionLimits, UsageReceipt

KEY = "synthetic-attestation-key-for-tests-only"
TOKEN = "synthetic-provider-credential"


def _config(tmp_path, *, config_overrides=None, **overrides):
    raw = {
        "endpoint": "https://example.test/v1", "model": "pinned-test-route",
        "credential_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "max_input_chars": 500, "max_output_tokens": 30, "max_attempts": 2,
        "currency": "USD", "max_cost_per_attempt": "0", "provider_enforces_limits": True,
        "fallback": "disabled", "upstream_retries": "disabled",
        **overrides,
    }
    path = tmp_path / "test-proof"
    payload = json.dumps(raw).encode()
    path.write_bytes(hmac.digest(KEY.encode(), payload, "sha256").hex().encode() + b"\n" + payload)
    return Settings(_env_file=None, llm_provider="openai_compatible", llm_provider_base_url=raw["endpoint"],
                    llm_model_id=raw["model"], llm_api_key=TOKEN, ai_route_attestation_path=path,
                    ai_route_attestation_key=KEY, **(config_overrides or {})), path


def test_valid_proof_binds_free_route_without_contacting_provider(tmp_path):
    config, _ = _config(tmp_path)
    route = bind_verified_route(config, ExecutionLimits(2, 500, 30))
    assert route.currency == "USD" and route.maximum_per_attempt == Decimal(0)
    assert route.model.requires_external_processing


@pytest.mark.parametrize("overrides", [
    {"model": "auto"}, {"model": "auto:default"}, {"fallback": "paid"}, {"provider_enforces_limits": False},
    {"upstream_retries": "enabled"}, {"max_cost_per_attempt": "0.01"},
    {"credential_sha256": "0" * 64}, {"expires_at": "2020-01-01T00:00:00Z"},
    {"endpoint": "http://example.test/v1"},
])
def test_signed_proof_does_not_override_route_safety(tmp_path, overrides):
    config, _ = _config(tmp_path, **overrides)
    assert bind_verified_route(config, ExecutionLimits(2, 500, 30)) is None


def test_rejects_retries_above_cap_and_tampered_signature(tmp_path):
    config, path = _config(tmp_path)
    assert bind_verified_route(config, ExecutionLimits(3, 500, 30)) is None
    path.write_bytes(path.read_bytes().replace(b"pinned-test-route", b"other-route"))
    assert bind_verified_route(config, ExecutionLimits(2, 500, 30)) is None


def _invoke(route):
    return route.model.invoke_structured(
        system_prompt="Extract synthetic facts", user_prompt="Synthetic resume content",
        output_schema=ModelExtraction, max_output_tokens=30,
    )


def test_bound_route_revalidates_changed_proof_before_dispatch(tmp_path, monkeypatch):
    config, path = _config(tmp_path)
    route = bind_verified_route(config, ExecutionLimits(2, 500, 30))
    assert route is not None

    def unexpected_client(**kwargs):
        pytest.fail("A changed policy must stop the request before opening the client")

    monkeypatch.setattr(httpx, "Client", unexpected_client)
    path.unlink()
    with pytest.raises(ExecutionDenied) as error:
        _invoke(route)
    assert error.value.blockers == (Blocker.COST_UNVERIFIABLE,)


@pytest.mark.parametrize(("model_field", "complete_usage"), [
    ("exact", True), ("exact", False), ("absent", True), ("different", True), ("longer-prefix-match", True),
])
def test_verified_route_receipt_uses_metadata_from_wire(tmp_path, monkeypatch, model_field, complete_usage):
    expected_model = "p" * 80
    config, _ = _config(tmp_path, model=expected_model)
    route = bind_verified_route(config, ExecutionLimits(1, 500, 30))
    assert route is not None
    calls = []

    def provider(request):
        calls.append(request)
        payload = json.loads(request.content)
        assert payload["model"] == expected_model
        assert payload["max_completion_tokens"] == 30
        assert payload["response_format"]["json_schema"]["strict"] is True
        response = {
            "id": "synthetic", "created": 1, "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"facts": []}'}}],
        }
        response["usage"] = ({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
                             if complete_usage else {"prompt_tokens": 10})
        if model_field != "absent":
            response["model"] = {
                "exact": expected_model, "different": "other", "longer-prefix-match": expected_model + "-other",
            }[model_field]
        return httpx.Response(200, json=response)

    def transport_client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return httpx.Client(transport=httpx.MockTransport(provider), **kwargs)

    monkeypatch.setattr("app.llm.openai_compatible.httpx", SimpleNamespace(Client=transport_client))
    assert _invoke(route) == ModelExtraction(facts=[])
    assert len(calls) == 1
    expected = (UsageReceipt("openai_compatible", expected_model, 10, 5 if complete_usage else None, Decimal(0))
                if model_field == "exact" else UsageReceipt(ceiling_breached=True))
    assert route.receipt() == expected
