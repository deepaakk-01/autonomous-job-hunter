from __future__ import annotations

import json

import pytest

from app.core.config import Settings
from app.llm.interface import UnsupportedStructuredOutputError
from app.cli.llm_smoke_test import SmokeTestError, run_smoke_test


def _config(**overrides: object) -> Settings:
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


class SyntheticModel:
    requires_external_processing = True
    last_token_usage = {"input_tokens": 19, "output_tokens": 22, "total_tokens": 41}

    def __init__(self, response: object):
        self.response = response
        self.calls = 0

    def invoke_structured(self, **kwargs: object) -> object:
        self.calls += 1
        assert "Alex Example" in str(kwargs["user_prompt"])
        assert "untrusted" in str(kwargs["system_prompt"]).lower()
        assert "tool" not in kwargs
        return self.response


def _fact(value: object, quote: str) -> dict[str, object]:
    return {
        "fact_type": "technical_skill",
        "fact_value": value,
        "evidence": [{"segment_id": "segment-000003", "quote": quote}],
    }


def test_smoke_test_requires_both_explicit_authorizations_before_provider_creation() -> None:
    created: list[bool] = []

    def factory(_: Settings) -> SyntheticModel:
        created.append(True)
        return SyntheticModel({"facts": []})

    with pytest.raises(SmokeTestError, match="--authorize-external-processing"):
        run_smoke_test(_config(), model_factory=factory)  # type: ignore[arg-type]
    assert created == []
    with pytest.raises(SmokeTestError, match="LLM_EXTERNAL_PROCESSING_ENABLED"):
        run_smoke_test(
            _config(llm_external_processing_enabled=False),
            authorize_external_processing=True,
            model_factory=factory,  # type: ignore[arg-type]
        )
    assert created == []


def test_smoke_test_fails_safely_for_missing_provider_configuration() -> None:
    config = _config(llm_api_key=None)
    with pytest.raises(SmokeTestError, match="LLM_PROVIDER_BASE_URL") as error:
        run_smoke_test(config, authorize_external_processing=True)
    assert "test-only-key" not in str(error.value)


def test_smoke_test_uses_full_synthetic_pipeline_and_reports_individual_pending_facts() -> None:
    quote = "Technical skills: Python and PostgreSQL"
    model = SyntheticModel({"facts": [_fact("Python", quote), _fact("PostgreSQL", quote)]})
    report = run_smoke_test(
        _config(), authorize_external_processing=True, model_factory=lambda _: model  # type: ignore[arg-type]
    )

    assert model.calls == 1
    assert report.model_id == "synthetic-model"
    assert report.elapsed_seconds >= 0
    assert report.token_usage == model.last_token_usage
    assert [fact.fact_value for fact in report.extraction.facts] == ["Python", "PostgreSQL"]
    assert all(fact.verification_status == "pending" for fact in report.extraction.facts)
    assert all(fact.evidence[0].quote == quote for fact in report.extraction.facts)


def test_smoke_test_reports_unsupported_structured_output_safely() -> None:
    class UnsupportedModel(SyntheticModel):
        def invoke_structured(self, **kwargs: object) -> object:
            raise UnsupportedStructuredOutputError("provider-private details")

    model = UnsupportedModel({})
    with pytest.raises(SmokeTestError, match="does not support strict JSON Schema") as error:
        run_smoke_test(
            _config(), authorize_external_processing=True, model_factory=lambda _: model  # type: ignore[arg-type]
        )
    assert "provider-private details" not in str(error.value)


def test_synthetic_cli_diagnostic_flag_reports_safe_application_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import llm_smoke_test

    diagnostic = {
        "stage": "application_schema_validation",
        "origin": "application",
        "fact_category": "technical_skill",
        "fact_value_type": "dict",
        "fact_value_preview": "{'summary': 'Python'}",
        "schema_error": "string_type at ('facts', 0)",
        "routed_model": "unavailable",
    }

    def fail(*_: object, **__: object) -> object:
        raise llm_smoke_test.SmokeTestError("invalid synthetic output", diagnostic)

    monkeypatch.setattr(llm_smoke_test, "run_smoke_test", fail)
    assert llm_smoke_test.main(["--authorize-external-processing", "--debug-synthetic-response"]) == 1
    printed = capsys.readouterr().err
    assert "application_schema_validation" in printed
    assert "technical_skill" in printed
    assert "LLM_API_KEY" not in printed
    assert "Authorization" not in printed

    assert llm_smoke_test.main(["--authorize-external-processing"]) == 1
    assert "application_schema_validation" not in capsys.readouterr().err

