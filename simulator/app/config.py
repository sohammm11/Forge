from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class SimulatorSettings(BaseSettings):
    """Configuration for the Simulated External Service loaded from .env."""

    simulator_app_name: str = "FORGE-Simulator"
    simulator_app_env: str = "development"
    simulator_database_url: str

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = SimulatorSettings()
