from pathlib import Path
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve the repository root (.env lives one level above backend/)
REPO_ROOT = Path(__file__).resolve().parents[3]

ALLOWED_SIMULATOR_HOSTS = {"localhost", "127.0.0.1", "simulator"}


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    app_name: str = "FORGE"
    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str
    simulator_base_url: str = "http://localhost:8001"
    gemini_api_key: str | None = None
    llm_default_provider: str = "gemini"
    llm_default_model: str = "gemini-3.8-flash"
    llm_timeout_seconds: float = 30.0
    forge_operator_token: str | None = None
    cors_allowed_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("simulator_base_url")
    @classmethod
    def _validate_simulator_url(cls, value: str) -> str:
        """Restrict simulator_base_url to allowlisted local/test hosts."""
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in ALLOWED_SIMULATOR_HOSTS:
            raise ValueError(
                f"simulator_base_url host {parsed.hostname!r} is not in allowlist "
                f"{sorted(ALLOWED_SIMULATOR_HOSTS)}"
            )
        return value.rstrip("/")


settings = Settings()
