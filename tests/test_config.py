from pathlib import Path

from enterprise_ai_data.config import get_settings


def test_default_settings(monkeypatch):
    for key in (
        "APP_ENV",
        "LOG_LEVEL",
        "MODEL_PROVIDER",
        "OLLAMA_BASE_URL",
        "DATA_DIR",
        "API_AUTH_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = get_settings()

    assert settings.app_env == "local"
    assert settings.log_level == "INFO"
    assert settings.model_provider == "ollama"
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.data_dir == Path("./data")
    assert settings.api_auth_token is None


def test_environment_overrides(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("MODEL_PROVIDER", "local")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11434/")
    monkeypatch.setenv("DATA_DIR", "./test-data")
    monkeypatch.setenv("API_AUTH_TOKEN", "local-test-secret")

    settings = get_settings()

    assert settings.app_env == "test"
    assert settings.log_level == "DEBUG"
    assert settings.model_provider == "local"
    assert settings.ollama_base_url == "http://localhost:11434"
    assert settings.data_dir == Path("./test-data")
    assert settings.api_auth_token == "local-test-secret"
