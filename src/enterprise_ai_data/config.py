"""Safe environment-based application configuration."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    app_env: str
    log_level: str
    model_provider: str
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_seconds: float
    data_dir: Path
    api_auth_token: str | None


def get_settings() -> Settings:
    """Load local application settings without requiring cloud credentials."""
    token = os.getenv("API_AUTH_TOKEN", "").strip() or None

    return Settings(
        app_env=os.getenv("APP_ENV", "local").strip().lower(),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        model_provider=os.getenv("MODEL_PROVIDER", "ollama").strip().lower(),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2:3b").strip(),
        ollama_timeout_seconds=float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "60")),
        data_dir=Path(os.getenv("DATA_DIR", "./data")),
        api_auth_token=token,
    )
