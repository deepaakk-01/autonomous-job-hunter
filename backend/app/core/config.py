from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=".env",
        env_file_encoding="utf-8",
    )

    app_name: str = "Autonomous Job Hunter AI API"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"


settings = Settings()
