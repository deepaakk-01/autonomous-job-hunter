"""Bind an OpenAI endpoint only to a short-lived proof from a routing authority."""
import hashlib
import hmac
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.llm.openai_compatible import OpenAICompatibleStructuredModel
from app.services.external_execution import Blocker, BoundRoute, ExecutionDenied, ExecutionLimits, UsageReceipt


class RouteProof(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    endpoint: str
    model: str = Field(min_length=1, max_length=80)
    credential_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    expires_at: AwareDatetime
    max_input_chars: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    max_attempts: int = Field(ge=1, le=4)
    currency: Literal["USD"]
    max_cost_per_attempt: Literal["0"]
    provider_enforces_limits: Literal[True]
    fallback: Literal["disabled"]
    upstream_retries: Literal["disabled"]


def _proof(config: Settings, limits: ExecutionLimits) -> RouteProof | None:
    path, key = config.ai_route_attestation_path, config.ai_route_attestation_key
    if not path or not key or not config.llm_api_key or config.llm_provider != "openai_compatible":
        return None
    key_bytes = key.get_secret_value().encode()
    if len(key_bytes) < 32:
        return None
    try:
        with path.open("rb") as file:
            signed = file.read(8193)
        if len(signed) > 8192:
            return None
        signature, payload = signed.split(b"\n", 1)
        if not hmac.compare_digest(signature.strip(), hmac.digest(key_bytes, payload, "sha256").hex().encode()):
            return None
        proof = RouteProof.model_validate_json(payload)
        url = urlsplit(proof.endpoint)
        if url.username or url.password or url.query or url.fragment or not url.hostname:
            return None
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}):
            return None
        if (
            proof.endpoint != str(config.llm_provider_base_url) or proof.model != config.llm_model_id
            or proof.model.casefold() == "auto" or proof.model.casefold().startswith("auto:")
            or proof.expires_at <= datetime.now(UTC)
            or proof.credential_sha256 != hashlib.sha256(config.llm_api_key.get_secret_value().encode()).hexdigest()
            or limits.input_chars > proof.max_input_chars or limits.output_tokens > proof.max_output_tokens
            or limits.attempts > proof.max_attempts
        ):
            return None
        return proof
    except (OSError, ValueError):
        return None


def bind_verified_route(config: Settings, limits: ExecutionLimits) -> BoundRoute | None:
    proof = _proof(config, limits)
    if proof is None:
        return None
    provider = OpenAICompatibleStructuredModel(config, strict_network=True)

    class PinnedModel:
        requires_external_processing = True

        @property
        def received_verified_transport_metadata(self) -> bool:
            return provider.received_verified_transport_metadata

        def invoke_structured(self, **kwargs):
            if _proof(config, limits) != proof:
                raise ExecutionDenied(Blocker.COST_UNVERIFIABLE)
            return provider.invoke_structured(**kwargs)

    def receipt() -> UsageReceipt:
        if provider.last_routed_model != proof.model:
            return UsageReceipt(ceiling_breached=True)
        usage = provider.last_token_usage or {}
        return UsageReceipt("openai_compatible", proof.model, usage.get("input_tokens"),
                            usage.get("output_tokens"), Decimal(0))

    return BoundRoute(proof.currency, Decimal(0), PinnedModel(), receipt)
