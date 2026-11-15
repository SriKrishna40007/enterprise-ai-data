import asyncio

import pytest

from enterprise_ai_data.models import (
    ModelProvider,
    ModelProviderError,
    ModelRequest,
    ModelResponse,
    ModelResponseError,
    ModelTimeoutError,
    ProviderUnavailableError,
)


def test_model_request_defaults():
    request = ModelRequest(prompt="Explain zero trust")

    assert request.model is None
    assert request.temperature == 0.2
    assert request.max_tokens == 1024
    assert request.options == {}


def test_model_response_contract():
    response = ModelResponse(
        content="Zero trust verifies every access request.",
        model="test-model",
        provider="mock",
    )

    assert response.done is True
    assert response.provider == "mock"


def test_provider_interface_requires_generate():
    with pytest.raises(TypeError):
        ModelProvider()


def test_mock_provider_implements_common_interface():
    class MockProvider(ModelProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            return ModelResponse(
                content=f"Mock response: {request.prompt}",
                model=request.model or "mock-model",
                provider="mock",
            )

    response = asyncio.run(MockProvider().generate(ModelRequest(prompt="Hello")))

    assert response.content == "Mock response: Hello"
    assert response.provider == "mock"


@pytest.mark.parametrize(
    "error_type",
    [
        ProviderUnavailableError,
        ModelTimeoutError,
        ModelResponseError,
    ],
)
def test_provider_errors_share_common_base(error_type):
    assert issubclass(error_type, ModelProviderError)


@pytest.mark.parametrize(
    "overrides",
    [
        {"prompt": ""},
        {"prompt": "   "},
        {"prompt": None},
        {"model": ""},
        {"model": "   "},
        {"system_prompt": 123},
        {"temperature": -0.1},
        {"temperature": 2.1},
        {"temperature": float("nan")},
        {"temperature": float("inf")},
        {"temperature": True},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": True},
        {"options": []},
    ],
)
def test_model_request_rejects_invalid_values(overrides):
    values = {"prompt": "Valid prompt"}
    values.update(overrides)

    with pytest.raises(ValueError):
        ModelRequest(**values)


@pytest.mark.parametrize("temperature", [0, 0.2, 1, 2])
def test_model_request_accepts_temperature_boundaries(temperature):
    request = ModelRequest(prompt="Valid prompt", temperature=temperature)

    assert request.temperature == temperature


def test_model_request_accepts_minimum_token_limit():
    request = ModelRequest(prompt="Valid prompt", max_tokens=1)

    assert request.max_tokens == 1
