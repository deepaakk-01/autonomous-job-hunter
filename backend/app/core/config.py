from pathlib import Path

from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
    )

    app_name: str = "Autonomous Job Hunter AI API"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    app_environment: Literal["production", "local_development"] = "production"
    # FastAPI's URL is the restricted runtime role. Alembic has its own URL.
    database_url: str = "postgresql+psycopg://ajh_runtime@localhost:5433/autonomous_job_hunter"
    migration_database_url: SecretStr | None = Field(default=None, repr=False)
    document_storage_root: Path = PROJECT_ROOT / ".local-storage" / "documents"
    resume_upload_max_bytes: int = Field(
        default=10_485_760,
        gt=0,
        description=(
            "Development safety cap (10 MiB); not a product-approved upload limit."
        ),
    )
    # Configurable local-development safeguards, not approved product limits.
    resume_parse_max_pages: int = Field(default=250, gt=0)
    resume_parse_max_uncompressed_bytes: int = Field(default=52_428_800, gt=0)
    resume_parse_max_package_entries: int = Field(default=4096, gt=0)
    resume_parse_max_text_chars: int = Field(default=2_000_000, gt=0)
    llm_provider: Literal["openai_compatible"] | None = None
    llm_provider_base_url: AnyHttpUrl | None = None
    llm_api_key: SecretStr | None = Field(default=None, repr=False)
    llm_model_id: str | None = None
    ai_route_attestation_path: Path | None = None
    ai_route_attestation_key: SecretStr | None = Field(default=None, repr=False)
    ai_local_freellmapi_acknowledge_risk: bool = False
    ai_local_freellmapi_privacy_confirmed: bool = False
    ai_local_freellmapi_groq_key_sha256: str | None = None
    llm_external_processing_enabled: bool = False
    llm_request_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    llm_max_retries: int = Field(default=2, ge=0, le=3)
    llm_retry_backoff_seconds: float = Field(default=0.5, ge=0, le=5)
    llm_max_input_chars: int = Field(default=100_000, gt=0)
    llm_max_output_tokens: int = Field(default=4096, gt=0, le=16_000)
    llm_max_output_chars: int = Field(default=65_536, gt=0)
    llm_max_facts: int = Field(default=100, gt=0)
    llm_max_evidence_per_fact: int = Field(default=5, gt=0)
    jwt_secret_key: SecretStr | None = Field(default=None, repr=False)
    jsearch_api_key: SecretStr | None = Field(default=None, repr=False)
    indeed_api_key: SecretStr | None = Field(default=None, repr=False)
    tavily_api_key: SecretStr | None = Field(default=None, repr=False)
    jsearch_pages_per_hunt: int = Field(default=6, ge=0, le=6)
    indeed_pages_per_hunt: int = Field(default=4, ge=0, le=6)
    tavily_requests_per_hunt: int = Field(default=8, ge=0, le=8)
    hunt_freshness_seconds: int = Field(default=900, ge=60, le=86_400)
    hunt_automatic_limit: int = Field(default=10, ge=0, le=10)


settings = Settings()
