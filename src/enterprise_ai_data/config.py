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
    data_dir: Path


def get_settings() -> Settings:
    """Load local application settings without requiring cloud credentials."""
    return Settings(
        app_env=os.getenv("APP_ENV", "local"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        model_provider=os.getenv("MODEL_PROVIDER", "ollama"),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
        data_dir=Path(os.getenv("DATA_DIR", "./data")),
    )
