"""Provider-neutral structured extraction model contract."""
from __future__ import annotations

import json
from typing import Protocol, TypeVar

from pydantic import BaseModel

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class ModelCallError(RuntimeError):
    """Base class for safe, non-sensitive model failures."""


class TransientModelError(ModelCallError):
    """A bounded retry may succeed (timeout, rate limit, or server failure)."""


class ProviderRateLimitError(TransientModelError):
    http_status = 429

    def __init__(self, message: str, *, retry_after_seconds: int | None = None):
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class ProviderCooldownActive(ModelCallError):
    def __init__(self, retry_after_seconds: int):
        self.retry_after_seconds = retry_after_seconds
        super().__init__("Provider cooldown is active")


class ProviderTransportError(TransientModelError):
    pass


class ProviderInputLimitError(ModelCallError):
    pass


class ProviderAuthenticationError(ModelCallError):
    pass


class UnsupportedStructuredOutputError(ModelCallError):
    pass


class StructuredOutputParseError(UnsupportedStructuredOutputError):
    pass


class StructuredOutputLimitError(UnsupportedStructuredOutputError):
    pass


class ProviderRequestError(ModelCallError):
    pass


def provider_failure_code(error: ModelCallError) -> str:
    if isinstance(error, ProviderInputLimitError):
        return "provider_input_limit"
    if isinstance(error, StructuredOutputLimitError):
        return "output_limit"
    if isinstance(error, StructuredOutputParseError):
        return "structured_output_parse_error"
    if isinstance(error, UnsupportedStructuredOutputError):
        return "provider_schema_rejected"
    if isinstance(error, ProviderRateLimitError):
        return "provider_rate_limited"
    if isinstance(error, ProviderCooldownActive):
        return "provider_cooldown_active"
    if isinstance(error, ProviderTransportError):
        return "provider_transport_failure"
    if isinstance(error, ProviderAuthenticationError):
        return "provider_authentication_failed"
    if isinstance(error, TransientModelError):
        return "provider_temporarily_unavailable"
    return "provider_request_failed"


class StructuredExtractionModel(Protocol):
    requires_external_processing: bool

    def invoke_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_schema: type[SchemaT],
        max_output_tokens: int,
    ) -> SchemaT | dict[str, object]: ...


def synthetic_response_diagnostic(
    raw: object, *, stage: str, schema_error: str, origin: str,
    fact_index: int = 0, secret: str = "",
) -> dict[str, str]:
    """Bounded diagnostics for the CLI's generated resume only."""
    metadata = getattr(raw, "response_metadata", None)
    routed = metadata.get("model_name") or metadata.get("model") if isinstance(metadata, dict) else None
    content = getattr(raw, "content", raw)
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            pass
    fact = None
    if isinstance(content, dict):
        facts = content.get("facts")
        if isinstance(facts, list) and 0 <= fact_index < len(facts):
            fact = facts[fact_index]
    category = fact.get("fact_type") if isinstance(fact, dict) else None
    value = fact.get("fact_value", fact.get("fact_value_json")) if isinstance(fact, dict) else content
    preview = ascii(value)
    if secret:
        preview = preview.replace(secret, "[redacted]")
    return {
        "stage": stage,
        "origin": origin,
        "fact_category": str(category)[:64] if category is not None else "unknown",
        "fact_value_type": type(value).__name__,
        "fact_value_preview": preview[:160] + ("..." if len(preview) > 160 else ""),
        "schema_error": schema_error[:160],
        "routed_model": str(routed).replace(secret, "[redacted]")[:80] if routed and secret else (str(routed)[:80] if routed else "unavailable"),
    }

