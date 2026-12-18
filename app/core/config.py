from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Central application configuration.

    Values are loaded from environment variables or the .env file.
    Environment variables take precedence over .env values.
    """

    app_name: str = "PostgreSQL Migration Platform"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    database_url: str = "sqlite:///./migration_platform.db"
    dump_storage_dir: Path = Path("./storage/dumps")
    artifacts_dir: Path = Path("./artifacts")
    max_dump_size_bytes: int = 500 * 1024 * 1024
    pg_restore_binary: str = "pg_restore"
    pg_restore_timeout_seconds: int = 30

    llm_enabled: bool = False
    llm_provider: str = "none"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: int = 20
    llm_fallback_enabled: bool = True
    llm_fallback_provider: str = "groq"
    llm_fallback_base_url: str = "https://api.groq.com/openai/v1"
    llm_fallback_api_key: str | None = None
    llm_fallback_model: str = "llama-3.3-70b-versatile"
    llm_fallback_timeout_seconds: int = 20
    source_postgres_url: str | None = None
    target_postgres_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached application settings instance."""
    return Settings()