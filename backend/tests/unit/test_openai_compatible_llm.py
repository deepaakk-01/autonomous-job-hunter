from __future__ import annotations

import sys
import types
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.tracers.context import tracing_v2_callback_var
from langsmith import get_tracing_context, tracing_context

from app.core.config import Settings
from app.llm.interface import (
    ProviderRequestError,
    ProviderAuthenticationError,
    ProviderInputLimitError,
    ProviderRateLimitError,
    ProviderTransportError,
    TransientModelError,
    StructuredOutputLimitError,
    StructuredOutputParseError,
    UnsupportedStructuredOutputError,
)
from app.llm.openai_compatible import OpenAICompatibleStructuredModel
from app.schemas.candidate_facts import ModelExtraction


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "llm_provider": "openai_compatible",
        "llm_provider_base_url": "https://provider.example.test/v1",
        "llm_api_key": "test-only-key",
        "llm_model_id": "synthetic-model",
        "llm_external_processing_enabled": True,
    }
    values.update(overrides)
    return Settings(**values)


def _install_fake_chat_openai(monkeypatch: pytest.MonkeyPatch, *, invoke_result: object = None,
                              invoke_error: Exception | None = None, wire: httpx.Response | None = None):
    calls: dict[str, object] = {}

    class FakeRunnable:
        def invoke(self, messages: object, *, config: dict[str, object]) -> object:
            calls["messages"] = messages
            calls["invoke_config"] = config
            calls["tracing_context"] = get_tracing_context().get("enabled")
            calls["langchain_tracer"] = tracing_v2_callback_var.get()
            if wire is not None:
                client = calls["client_kwargs"]["http_client"]
                for hook in client.event_hooks["response"]:
                    hook(wire)
            if invoke_error is not None:
                raise invoke_error
            return invoke_result

    class FakeChatOpenAI:
        def __init__(self, **kwargs: object) -> None:
            calls["client_kwargs"] = kwargs

        def with_structured_output(self, schema: object, **kwargs: object) -> FakeRunnable:
            calls["schema"] = schema
            calls["structured_kwargs"] = kwargs
            return FakeRunnable()

    fake_module = types.ModuleType("langchain_openai")
    fake_module.ChatOpenAI = FakeChatOpenAI  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "langchain_openai", fake_module)
    return calls


def test_adapter_invokes_installed_langchain_contract_without_external_tracing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = ModelExtraction(facts=[])
    raw = SimpleNamespace(
        usage_metadata={"input_tokens": 21, "output_tokens": 4, "total_tokens": 25},
        response_metadata={},
    )
    calls = _install_fake_chat_openai(
        monkeypatch,
        invoke_result={"raw": raw, "parsed": parsed, "parsing_error": None},
    )
    adapter = OpenAICompatibleStructuredModel(_settings())

    with tracing_context(enabled=True):
        ambient_tracer = object()
        tracer_token = tracing_v2_callback_var.set(ambient_tracer)  # type: ignore[arg-type]
        try:
            response = adapter.invoke_structured(
                system_prompt="test system",
                user_prompt="synthetic only",
                output_schema=ModelExtraction,
                max_output_tokens=77,
            )
            assert tracing_v2_callback_var.get() is ambient_tracer
        finally:
            tracing_v2_callback_var.reset(tracer_token)

    assert response is parsed
    client_kwargs = calls["client_kwargs"]
    assert client_kwargs["model"] == "synthetic-model"  # type: ignore[index]
    assert client_kwargs["base_url"] == "https://provider.example.test/v1"  # type: ignore[index]
    assert client_kwargs["timeout"] == 30.0  # type: ignore[index]
    assert client_kwargs["max_retries"] == 0  # type: ignore[index]
    assert client_kwargs["max_tokens"] == 77  # type: ignore[index]
    structured_kwargs = calls["structured_kwargs"]
    assert structured_kwargs == {
        "method": "json_schema", "strict": True, "include_raw": True
    }
    assert calls["invoke_config"] == {"callbacks": []}
    assert calls["tracing_context"] is False
    assert calls["langchain_tracer"] is None
    assert adapter.last_token_usage == {
        "input_tokens": 21, "output_tokens": 4, "total_tokens": 25
    }


def test_strict_output_schema_omits_pydantic_field_constraints() -> None:
    from langchain_core.utils.function_calling import convert_to_openai_tool

    schema = ModelExtraction.model_json_schema()
    evidence_schema = schema["$defs"]["ScalarModelFact"]["properties"]["evidence"]
    assert "minItems" not in evidence_schema
    assert "minItems" not in str(schema)
    converted = convert_to_openai_tool(ModelExtraction, strict=True)
    assert converted["function"]["strict"] is True
    assert converted["function"]["parameters"]["additionalProperties"] is False


def test_adapter_reports_unparseable_or_unsupported_structured_response_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install_fake_chat_openai(
        monkeypatch,
        invoke_result={
            "raw": SimpleNamespace(usage_metadata=None, response_metadata={}),
            "parsed": None,
            "parsing_error": ValueError("private synthetic response detail"),
        },
    )
    adapter = OpenAICompatibleStructuredModel(_settings())
    with pytest.raises(UnsupportedStructuredOutputError) as error:
        adapter.invoke_structured(
            system_prompt="system", user_prompt="synthetic", output_schema=ModelExtraction,
            max_output_tokens=100,
        )
    assert "private synthetic response detail" not in str(error.value)
    assert adapter.last_token_usage is None
    assert calls["structured_kwargs"]["strict"] is True  # type: ignore[index]


def test_synthetic_langchain_diagnostic_is_bounded_and_redacts_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = SimpleNamespace(
        content='{"facts":[{"fact_type":"technical_skill","fact_value":"test-only-key"}]}',
        response_metadata={"model_name": "routed-model"},
        usage_metadata=None,
    )
    _install_fake_chat_openai(monkeypatch, invoke_result={
        "raw": raw, "parsed": None, "parsing_error": ValueError("private parser text")
    })
    adapter = OpenAICompatibleStructuredModel(
        _settings(), debug_synthetic_response=True
    )
    with pytest.raises(UnsupportedStructuredOutputError):
        adapter.invoke_structured(
            system_prompt="system", user_prompt="synthetic", output_schema=ModelExtraction,
            max_output_tokens=100,
        )
    diagnostic = adapter.last_synthetic_diagnostic
    assert diagnostic is not None
    assert diagnostic["origin"] == "langchain"
    assert diagnostic["fact_category"] == "technical_skill"
    assert diagnostic["fact_value_type"] == "str"
    assert "test-only-key" not in str(diagnostic)
    assert diagnostic["routed_model"] == "routed-model"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (type("BadRequestError", (Exception,), {"status_code": 400})("private"), ProviderRequestError),
        (type("BadRequestError", (Exception,), {"status_code": 400, "param": "response_format.json_schema"})("private"),
         UnsupportedStructuredOutputError),
        (type("LengthFinishReasonError", (Exception,), {})("private"), StructuredOutputLimitError),
        (type("AuthenticationError", (Exception,), {"status_code": 401})("private"), ProviderAuthenticationError),
        (type("RateLimitError", (Exception,), {"status_code": 429})("private"), ProviderRateLimitError),
        (type("APITimeoutError", (Exception,), {})("private"), ProviderTransportError),
        (type("BadRequestError", (Exception,), {"status_code": 400, "code": "context_length_exceeded"})("private"), ProviderInputLimitError),
        (type("InternalServerError", (Exception,), {"status_code": 500})("private"), TransientModelError),
    ],
)
def test_adapter_classifies_provider_errors_without_exposing_messages(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: type[Exception]
) -> None:
    _install_fake_chat_openai(monkeypatch, invoke_error=error)
    adapter = OpenAICompatibleStructuredModel(_settings())
    with pytest.raises(expected) as wrapped:
        adapter.invoke_structured(
            system_prompt="system", user_prompt="synthetic", output_schema=ModelExtraction,
            max_output_tokens=100,
        )
    assert "private" not in str(wrapped.value)


def test_adapter_rejects_incomplete_provider_configuration_without_fallback() -> None:
    with pytest.raises(ValueError, match="configuration is incomplete"):
        OpenAICompatibleStructuredModel(_settings(llm_api_key=None))


@pytest.mark.parametrize(("headers", "delay"), [
    ({"Retry-After": "41"}, 41),
    ({"Retry-After": "0"}, 0),
    ({"Retry-After": "private invalid value"}, None),
    ({"Retry-After": "3", "X-RateLimit-Remaining-Tokens": "0", "X-RateLimit-Reset-Tokens": "1m0.1s"}, 61),
    ({"X-RateLimit-Remaining-Requests": "2", "X-RateLimit-Reset-Requests": "1h"}, None),
])
def test_http_429_exposes_only_a_numeric_server_wait(monkeypatch, headers, delay):
    from openai import RateLimitError

    wire = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://provider.example.test/v1"),
                          json={"usage": {"prompt_tokens": 123}, "error": {"message": "private upstream detail"}})
    error = RateLimitError("private upstream detail", response=wire, body=None)
    observed = _install_fake_chat_openai(monkeypatch, invoke_error=error, wire=wire)
    model = OpenAICompatibleStructuredModel(_settings(), strict_network=True)
    with pytest.raises(ProviderRateLimitError) as wrapped:
        model.invoke_structured(system_prompt="system", user_prompt="synthetic", output_schema=ModelExtraction,
                                max_output_tokens=100)
    assert (wrapped.value.http_status, wrapped.value.retry_after_seconds) == (429, delay)
    assert "private" not in str(wrapped.value) and model.last_token_usage is None
    assert not model.received_verified_transport_metadata and observed["client_kwargs"]["max_retries"] == 0


def test_retry_after_http_date_and_strict_parse_failure_metadata(monkeypatch):
    from app.llm.openai_compatible import _retry_after_seconds

    after = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    assert 58 <= _retry_after_seconds(httpx.Headers({"Retry-After": after})) <= 60

    wire = httpx.Response(200, json={"model": "served", "usage": {"prompt_tokens": 8, "completion_tokens": 3}},
                          headers={"X-Routed-Via": "groq/served", "X-FreeLLM-Cache": "OFF"})
    _install_fake_chat_openai(monkeypatch, wire=wire, invoke_result={"raw": None, "parsed": None,
                                                                   "parsing_error": ValueError("private")})
    model = OpenAICompatibleStructuredModel(_settings(), strict_network=True)
    with pytest.raises(StructuredOutputParseError):
        model.invoke_structured(system_prompt="system", user_prompt="synthetic", output_schema=ModelExtraction,
                                max_output_tokens=100)
    assert model.received_verified_transport_metadata and model.last_routed_model == "served"
    assert model.last_token_usage == {"input_tokens": 8, "output_tokens": 3}

