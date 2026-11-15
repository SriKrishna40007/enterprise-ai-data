"""Provider-independent model contracts and errors."""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ModelProviderError(Exception):
    """Base exception for model provider failures."""


class ProviderUnavailableError(ModelProviderError):
    """Raised when a model provider or requested model is unavailable."""


class ModelTimeoutError(ModelProviderError):
    """Raised when model inference exceeds its configured timeout."""


class ModelResponseError(ModelProviderError):
    """Raised when a provider returns an invalid or unusable response."""


@dataclass(frozen=True)
class ModelRequest:
    """Provider-independent inference request."""

    prompt: str
    model: str | None = None
    system_prompt: str | None = None
    temperature: float = 0.2
    max_tokens: int = 1024
    options: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("Prompt must be a non-empty string")

        if self.model is not None and (not isinstance(self.model, str) or not self.model.strip()):
            raise ValueError("Model must be a non-empty string when provided")

        if self.system_prompt is not None and not isinstance(self.system_prompt, str):
            raise ValueError("System prompt must be a string when provided")

        if isinstance(self.temperature, bool) or not isinstance(self.temperature, (int, float)):
            raise ValueError("Temperature must be a number between 0 and 2")

        if not math.isfinite(self.temperature) or not 0 <= self.temperature <= 2:
            raise ValueError("Temperature must be a number between 0 and 2")

        if (
            not isinstance(self.max_tokens, int)
            or isinstance(self.max_tokens, bool)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer")

        if not isinstance(self.options, dict):
            raise ValueError("Options must be a dictionary")


@dataclass(frozen=True)
class ModelResponse:
    """Normalized inference response."""

    content: str
    model: str
    provider: str
    done: bool = True
    metadata: dict[str, object] = field(default_factory=dict)


class ModelProvider(ABC):
    """Interface implemented by all model inference providers."""

    @abstractmethod
    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate a response for the supplied request."""
        raise NotImplementedError
