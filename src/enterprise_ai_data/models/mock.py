"""Deterministic, zero-dependency model provider for tests and local demos."""

from enterprise_ai_data.models.contracts import ModelProvider, ModelRequest, ModelResponse


class MockProvider(ModelProvider):
    """Return predictable responses without network or model dependencies."""

    def __init__(self, response_prefix: str = "Mock response: ") -> None:
        if not isinstance(response_prefix, str):
            raise ValueError("Mock response prefix must be a string")
        self.response_prefix = response_prefix

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate a deterministic response from the supplied prompt."""
        return ModelResponse(
            content=f"{self.response_prefix}{request.prompt}",
            model=request.model or "mock-model",
            provider="mock",
            done=True,
            metadata={"deterministic": True},
        )
