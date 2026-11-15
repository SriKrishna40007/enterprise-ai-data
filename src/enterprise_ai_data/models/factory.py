"""Construct configured model providers."""

from enterprise_ai_data.config import Settings
from enterprise_ai_data.models.contracts import ModelProvider
from enterprise_ai_data.models.mock import MockProvider
from enterprise_ai_data.models.ollama import OllamaProvider


def create_provider(settings: Settings) -> ModelProvider:
    """Create the explicitly configured provider; never silently fall back."""
    if settings.model_provider == "ollama":
        return OllamaProvider(
            base_url=settings.ollama_base_url,
            default_model=settings.ollama_model,
            timeout_seconds=settings.ollama_timeout_seconds,
        )

    if settings.model_provider == "mock":
        return MockProvider()

    raise ValueError(
        f"Unsupported model provider: {settings.model_provider!r}. "
        "Supported providers are 'ollama' and 'mock'."
    )
