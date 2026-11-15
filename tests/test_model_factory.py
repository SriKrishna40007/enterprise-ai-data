import pytest

from enterprise_ai_data.config import get_settings
from enterprise_ai_data.models import MockProvider, OllamaProvider
from enterprise_ai_data.models.factory import create_provider


def test_factory_creates_ollama_provider(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "45")

    provider = create_provider(get_settings())

    assert isinstance(provider, OllamaProvider)
    assert provider.default_model == "llama3.2:3b"
    assert provider.timeout_seconds == 45.0


def test_factory_creates_mock_provider(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")

    provider = create_provider(get_settings())

    assert isinstance(provider, MockProvider)


def test_factory_rejects_unsupported_provider(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "unsupported")

    with pytest.raises(ValueError, match="Unsupported model provider"):
        create_provider(get_settings())
