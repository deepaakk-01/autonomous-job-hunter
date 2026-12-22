"""Opt-in local policy for reviewed Groq routes on FreeLLMAPI Desktop."""
import hashlib
import hmac
import logging
import os
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import httpx

from app.core.config import Settings
from app.llm.openai_compatible import OpenAICompatibleStructuredModel
from app.services.external_execution import Blocker, BoundRoute, ExecutionDenied, ExecutionLimits, UsageReceipt

ENDPOINT = "http://127.0.0.1:31415/v1"
CHAIN = "ajh-free"
PINNED_MODEL = "openai/gpt-oss-120b"
PINNED_ROUTE = f"groq:{PINNED_MODEL}"
MODELS = frozenset({PINNED_MODEL, "openai/gpt-oss-20b", "qwen/qwen3.8-27b"})
DESKTOP_ARCHIVE_SHA256 = "449c3772e4fc18175276f8c450f102851fef7a4b7fa78e5d5eee93fcaa50cc65"
logger = logging.getLogger(__name__)


def _desktop_paths() -> tuple[Path, Path]:
    home = Path.home()
    db = Path(os.environ["APPDATA"]) / "FreeLLMAPI" / "freeapi.db"
    archive = home / "AppData/Local/Programs/freellmapi-desktop/resources/app.asar"
    return db, archive


def _inspect_route(config: Settings) -> tuple | None:
    """Read a fresh snapshot including WAL, without reading or decrypting upstream keys."""
    try:
        database, archive = _desktop_paths()
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != DESKTOP_ARCHIVE_SHA256:
                logger.debug("FreeLLMAPI admission denied: desktop_archive_mismatch")
                return None
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("BEGIN")
            unified = db.execute("SELECT value FROM settings WHERE key = 'unified_api_key'").fetchone()
            if not unified or not hmac.compare_digest(unified[0].encode(), config.llm_api_key.get_secret_value().encode()):
                logger.debug("FreeLLMAPI admission denied: unified_key_mismatch")
                return None
            route = _routing_snapshot(db, config.llm_model_id)
            if route is None:
                logger.debug("FreeLLMAPI admission denied: catalog_route_mismatch")
                return None
            keys = db.execute("""
                SELECT encrypted_key, base_url, proxy_encrypted, model_scope_json
                FROM api_keys WHERE platform = 'groq' AND enabled = 1
            """).fetchall()
            if len(keys) != 1:
                logger.debug("FreeLLMAPI admission denied: enabled_groq_credential_count")
                return None
            if any(keys[0][1:]):
                logger.debug("FreeLLMAPI admission denied: groq_credential_has_overrides")
                return None
            # Pin the encrypted credential selected by the operator. Never decrypt or print it.
            encrypted = keys[0][0]
            fingerprint = hashlib.sha256(encrypted.encode() if isinstance(encrypted, str) else encrypted).hexdigest()
            if fingerprint != config.ai_local_freellmapi_groq_key_sha256:
                logger.debug("FreeLLMAPI admission denied: groq_credential_fingerprint_mismatch")
                return None
            return route, fingerprint
    except (KeyError, OSError, sqlite3.Error, TypeError, AttributeError, ValueError):
        logger.debug("FreeLLMAPI admission denied: desktop_snapshot_unavailable")
        return None


def _routing_snapshot(db: sqlite3.Connection, model_id: str) -> tuple | None:
    if model_id == PINNED_ROUTE:
        rows = db.execute("""
            SELECT id, source, endpoint_scope, key_id, enabled FROM models
            WHERE platform = 'groq' AND model_id = ?
        """, (PINNED_MODEL,)).fetchall()
        if len(rows) == 1 and rows[0][1:] == ("catalog", "", None, 1):
            return rows[0]
        return None

    profiles = db.execute(
        "SELECT id, auto_include_new_models, routing_strategy FROM profiles WHERE lower(name) = ?", (CHAIN,),
    ).fetchall()
    if len(profiles) != 1 or profiles[0][1] != 0:
        return None
    members = db.execute("""
        SELECT m.platform, m.model_id, m.source, m.endpoint_scope, m.key_id, pm.priority
        FROM profile_models pm JOIN models m ON m.id = pm.model_db_id
        WHERE pm.profile_id = ? AND pm.enabled = 1 AND m.enabled = 1
        ORDER BY pm.priority, m.id
    """, (profiles[0][0],)).fetchall()
    if len(members) != len(MODELS) or {row[1] for row in members} != MODELS:
        return None
    if any(row[0] != "groq" or row[2:5] != ("catalog", "", None) for row in members):
        return None
    return profiles[0], tuple(members)


def _live_catalog_available(config: Settings) -> bool:
    try:
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            response = client.get(f"{ENDPOINT}/models", headers={
                "Authorization": f"Bearer {config.llm_api_key.get_secret_value()}",
                "Cache-Control": "no-store",
            })
            response.raise_for_status()
            models = response.json()["data"]
            if not isinstance(models, list):
                return False
            if config.llm_model_id == PINNED_ROUTE:
                # Discovery may expose only the unified family. Inspect the saved catalog for the variant.
                return True
            return any(isinstance(row, dict) and row.get("id") == config.llm_model_id for row in models)
    except httpx.HTTPStatusError as error:
        logger.debug("FreeLLMAPI admission denied: discovery_http_status=%d", error.response.status_code)
        return False
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        logger.debug("FreeLLMAPI admission denied: discovery_unavailable")
        return False


def _permitted_metadata(provider: OpenAICompatibleStructuredModel, models: frozenset[str]) -> bool:
    routes = {f"groq/{model}" for model in models}
    model = provider.last_routed_model
    if model not in models or provider.last_routed_via != f"groq/{model}" or provider.last_cache_status != "OFF":
        return False
    count, trail = provider.last_fallback_attempts, provider.last_fallback_trail
    if count is None and trail is None:
        return True
    if not count or not re.fullmatch(r"[1-9]|10", count) or not trail:
        return False
    hops = trail.split("; ")
    return len(hops) == int(count) and all(
        (match := re.fullmatch(r"([^ ]+) key[0-9]+=[a-z0-9_]+", hop)) and match[1] in routes for hop in hops
    )


def bind_local_route(config: Settings, limits: ExecutionLimits) -> BoundRoute | None:
    if config.app_environment != "local_development":
        return None
    if (
        not config.ai_local_freellmapi_acknowledge_risk or not config.ai_local_freellmapi_privacy_confirmed
        or config.llm_provider != "openai_compatible" or str(config.llm_provider_base_url) != ENDPOINT
        or config.llm_model_id not in {f"auto:{CHAIN}", PINNED_ROUTE} or not config.llm_api_key
        or not config.ai_local_freellmapi_groq_key_sha256
    ):
        logger.debug("FreeLLMAPI admission denied: local_policy_configuration_incomplete")
        return None
    if limits.attempts != 1 or not 0 < limits.input_chars <= 100_000 or not 0 < limits.output_tokens <= 4096:
        logger.debug("FreeLLMAPI admission denied: request_limits_outside_local_policy")
        return None
    snapshot = _inspect_route(config)
    if snapshot is None or not _live_catalog_available(config):
        return None
    models = frozenset({PINNED_MODEL}) if config.llm_model_id == PINNED_ROUTE else MODELS
    provider = OpenAICompatibleStructuredModel(config, strict_network=True, no_store=True)

    class CuratedModel:
        requires_external_processing = True

        @property
        def received_verified_transport_metadata(self) -> bool:
            return provider.received_verified_transport_metadata

        def invoke_structured(self, **kwargs):
            if not _live_catalog_available(config) or _inspect_route(config) != snapshot:
                raise ExecutionDenied(Blocker.COST_UNVERIFIABLE)
            return provider.invoke_structured(**kwargs)

    def receipt() -> UsageReceipt:
        if not _permitted_metadata(provider, models) or _inspect_route(config) != snapshot:
            return UsageReceipt(ceiling_breached=True)
        usage = provider.last_token_usage or {}
        # The reservation uses the operator's Free plan assumption. No billing receipt is available.
        return UsageReceipt("groq", provider.last_routed_model, usage.get("input_tokens"), usage.get("output_tokens"))

    return BoundRoute("USD", Decimal(0), CuratedModel(), receipt, billing_basis="operator_verified_free_tier")
