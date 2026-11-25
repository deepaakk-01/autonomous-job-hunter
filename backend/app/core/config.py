from pathlib import Path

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
    database_url: str = "postgresql+psycopg://localhost:5432/autonomous_job_hunter"


settings = Settings()
