"""Strict JSON-schema adapter for explicitly configured OpenAI-compatible APIs."""
from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
import re
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr

from app.core.config import Settings, settings
from app.llm.interface import (
    ProviderAuthenticationError,
    ProviderInputLimitError,
    ProviderRateLimitError,
    ProviderRequestError,
    ProviderTransportError,
    StructuredExtractionModel,
    StructuredOutputLimitError,
    StructuredOutputParseError,
    TransientModelError,
    UnsupportedStructuredOutputError,
    synthetic_response_diagnostic,
)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class OpenAICompatibleStructuredModel:
    """Lazy LangChain ChatOpenAI adapter; no implicit provider/key fallback."""

    requires_external_processing = True

    def __init__(
        self, config: Settings = settings, *, debug_synthetic_response: bool = False, strict_network: bool = False,
        no_store: bool = False,
    ) -> None:
        if (
            config.llm_provider != "openai_compatible"
            or config.llm_provider_base_url is None
            or config.llm_api_key is None
            or not config.llm_api_key.get_secret_value()
            or not config.llm_model_id
        ):
            raise ValueError("OpenAI-compatible LLM configuration is incomplete")
        self._base_url = str(config.llm_provider_base_url)
        self._api_key: SecretStr = config.llm_api_key
        self._model_id = config.llm_model_id
        self._timeout = config.llm_request_timeout_seconds
        self.last_token_usage: dict[str, int] | None = None
        self.last_synthetic_diagnostic: dict[str, str] | None = None
        self.last_routed_model: str | None = None
        self.last_routed_via: str | None = None
        self.last_fallback_attempts: str | None = None
        self.last_fallback_trail: str | None = None
        self.last_cache_status: str | None = None
        self._debug_synthetic_response = debug_synthetic_response
        self._strict_network = strict_network
        self._no_store = no_store

    @property
    def received_verified_transport_metadata(self) -> bool:
        """A successful strict-network response supplied a wire model identity."""
        return self._strict_network and self.last_routed_model is not None

    def invoke_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_schema: type[SchemaT],
        max_output_tokens: int,
    ) -> SchemaT | dict[str, object]:
        # Import on use so offline deployments and injected tests need no client.
        self.last_token_usage = None
        self.last_synthetic_diagnostic = None
        self.last_routed_model = None
        self.last_routed_via = self.last_fallback_attempts = self.last_fallback_trail = None
        self.last_cache_status = None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from langchain_core.tracers.context import tracing_v2_callback_var
            from langchain_openai import ChatOpenAI
            from langsmith import tracing_context
        except ImportError:
            raise ProviderRequestError("LLM adapter dependencies are unavailable") from None

        def capture_wire_metadata(response: httpx.Response) -> None:
            # SDK defaults can fill in an absent model or token count.
            if not response.is_success:
                return
            self.last_routed_via = response.headers.get("X-Routed-Via")
            self.last_fallback_attempts = response.headers.get("X-Fallback-Attempts")
            self.last_fallback_trail = response.headers.get("X-Fallback-Trail")
            self.last_cache_status = response.headers.get("X-FreeLLM-Cache")
            response.read()
            try:
                body = response.json()
            except ValueError:
                return
            if isinstance(body, dict):
                self.last_routed_model = self._reported_model(body.get("model"))
                self.last_token_usage = _wire_token_usage(body.get("usage"))

        client = httpx.Client(
            follow_redirects=False, trust_env=False, event_hooks={"response": [capture_wire_metadata]},
        ) if self._strict_network else None
        try:
            model = ChatOpenAI(
                model=self._model_id,
                base_url=self._base_url,
                api_key=self._api_key.get_secret_value(),
                timeout=self._timeout,
                max_retries=0,
                max_tokens=max_output_tokens,
                **({"default_headers": {"Cache-Control": "no-store"}, "use_responses_api": False}
                   if self._no_store else {}),
                **({"http_client": client} if client is not None else {}),
            )
            structured = model.with_structured_output(
                output_schema, method="json_schema", strict=True, include_raw=True
            )
            # Resume content must not be sent to LangSmith through ambient
            # tracing configuration or inherited callback handlers.
            trace_token = tracing_v2_callback_var.set(None)
            try:
                with tracing_context(enabled=False):
                    response = structured.invoke(
                        [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
                        config={"callbacks": []},
                    )
            finally:
                tracing_v2_callback_var.reset(trace_token)
            if not isinstance(response, dict):
                raise UnsupportedStructuredOutputError(
                    "LLM provider did not return the required structured response"
                )
            metadata = getattr(response.get("raw"), "response_metadata", None)
            if not self._strict_network:
                if isinstance(metadata, dict):
                    self.last_routed_model = self._reported_model(metadata.get("model_name") or metadata.get("model"))
                self.last_token_usage = _extract_token_usage(response.get("raw"))
            parsing_error = response.get("parsing_error")
            parsed = response.get("parsed")
            if isinstance(metadata, dict) and metadata.get("finish_reason") == "length":
                raise StructuredOutputLimitError("LLM structured output reached its token limit")
            if parsing_error is not None or parsed is None:
                if self._debug_synthetic_response:
                    self.last_synthetic_diagnostic = synthetic_response_diagnostic(
                        response.get("raw"), stage="structured_output_parse",
                        origin="langchain", schema_error=type(parsing_error).__name__ if parsing_error else "missing parsed value",
                        secret=self._api_key.get_secret_value(),
                    )
                raise StructuredOutputParseError(
                    "LLM provider could not satisfy the required structured output"
                )
            return parsed
        except UnsupportedStructuredOutputError:
            raise
        except Exception as exc:
            wire = getattr(exc, "response", None)
            status = wire.status_code if isinstance(wire, httpx.Response) else getattr(exc, "status_code", None)
            name = type(exc).__name__.lower()
            if name == "lengthfinishreasonerror":
                raise StructuredOutputLimitError("LLM structured output reached its token limit") from None
            if self._debug_synthetic_response:
                self.last_synthetic_diagnostic = synthetic_response_diagnostic(
                    None, stage="provider_request", origin="langchain",
                    schema_error=f"{type(exc).__name__}; HTTP {status if isinstance(status, int) else 'unavailable'}",
                    secret=self._api_key.get_secret_value(),
                )
            if status in (401, 403) or "authentication" in name or "permission" in name:
                raise ProviderAuthenticationError("LLM provider authentication failed") from None
            if status == 413 or getattr(exc, "code", None) in ("context_length_exceeded", "max_context_length"):
                raise ProviderInputLimitError("LLM provider input limit reached") from None
            if status == 429:
                delay = _retry_after_seconds(wire.headers) if isinstance(wire, httpx.Response) else None
                raise ProviderRateLimitError("LLM provider rate limited the request", retry_after_seconds=delay) from None
            if status == 408 or "timeout" in name or "connection" in name or isinstance(exc, httpx.TransportError):
                raise ProviderTransportError("LLM provider transport failed") from None
            if status == 409 or (isinstance(status, int) and status >= 500):
                raise TransientModelError("LLM provider request is temporarily unavailable") from None
            if self.received_verified_transport_metadata and name in {"validationerror", "jsondecodeerror", "outputparserexception"}:
                raise StructuredOutputParseError("LLM provider could not satisfy the required structured output") from None
            parameter = getattr(exc, "param", None)
            if (isinstance(parameter, str) and parameter.split(".", 1)[0] == "response_format"
                    or getattr(exc, "code", None) in {
                        "invalid_json_schema", "unsupported_response_format", "invalid_response_format",
                    }):
                raise UnsupportedStructuredOutputError(
                    "LLM provider does not support the required structured output"
                ) from None
            raise ProviderRequestError("LLM provider request failed") from None
        finally:
            if client is not None:
                client.close()

    def _reported_model(self, value: object) -> str | None:
        if isinstance(value, str) and 0 < len(value) <= 80 and self._api_key.get_secret_value() not in value:
            return value
        return None


def _retry_after_seconds(headers: httpx.Headers) -> int | None:
    waits = []
    value = headers.get("retry-after", "").strip()
    if re.fullmatch(r"[0-9]{1,15}", value):
        waits.append(int(value))
    elif value:
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is not None:
                waits.append(max(0, ceil((deadline - datetime.now(UTC)).total_seconds())))
        except (TypeError, ValueError, OverflowError):
            pass
    for dimension in ("requests", "tokens"):
        if headers.get(f"x-ratelimit-remaining-{dimension}", "").strip() != "0":
            continue
        reset = headers.get(f"x-ratelimit-reset-{dimension}", "").strip()
        if reset and (match := re.fullmatch(r"(?:(\d{1,6})h)?(?:(\d{1,6})m)?(?:(\d{1,6}(?:\.\d{1,6})?)s)?", reset)):
            hours, minutes, seconds = match.groups()
            waits.append(ceil(3600 * int(hours or 0) + 60 * int(minutes or 0) + float(seconds or 0)))
    return max(waits, default=None)


def _wire_token_usage(usage: object) -> dict[str, int] | None:
    if not isinstance(usage, dict) or usage.get("estimated") is True:
        return None
    counts = {
        "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens")),
        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
        "total_tokens": usage.get("total_tokens"),
    }
    return {name: count for name, count in counts.items() if type(count) is int and count >= 0} or None


def _extract_token_usage(raw: object) -> dict[str, int] | None:
    """Return only numeric usage counts; never retain raw provider messages."""
    usage_metadata = getattr(raw, "usage_metadata", None)
    if isinstance(usage_metadata, dict):
        counts = {
            "input_tokens": usage_metadata.get("input_tokens"),
            "output_tokens": usage_metadata.get("output_tokens"),
            "total_tokens": usage_metadata.get("total_tokens"),
        }
        if all(type(value) is int and value >= 0 for value in counts.values()):
            return counts  # type: ignore[return-value]
    response_metadata = getattr(raw, "response_metadata", None)
    if isinstance(response_metadata, dict):
        token_usage = response_metadata.get("token_usage") or response_metadata.get("usage")
        if isinstance(token_usage, dict):
            counts = {
                "input_tokens": token_usage.get("prompt_tokens", token_usage.get("input_tokens")),
                "output_tokens": token_usage.get("completion_tokens", token_usage.get("output_tokens")),
                "total_tokens": token_usage.get("total_tokens"),
            }
            if all(type(value) is int and value >= 0 for value in counts.values()):
                return counts  # type: ignore[return-value]
    return None

