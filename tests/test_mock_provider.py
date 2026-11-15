import asyncio

import pytest

from enterprise_ai_data.models import MockProvider, ModelRequest


def test_mock_provider_returns_deterministic_response():
    provider = MockProvider()

    first = asyncio.run(provider.generate(ModelRequest(prompt="Hello")))
    second = asyncio.run(provider.generate(ModelRequest(prompt="Hello")))

    assert first == second
    assert first.content == "Mock response: Hello"
    assert first.model == "mock-model"
    assert first.provider == "mock"
    assert first.metadata == {"deterministic": True}


def test_mock_provider_uses_requested_model():
    provider = MockProvider()

    response = asyncio.run(provider.generate(ModelRequest(prompt="Hello", model="custom-model")))

    assert response.model == "custom-model"


def test_mock_provider_supports_custom_prefix():
    provider = MockProvider(response_prefix="Test: ")

    response = asyncio.run(provider.generate(ModelRequest(prompt="Hello")))

    assert response.content == "Test: Hello"


def test_mock_provider_rejects_invalid_prefix():
    with pytest.raises(ValueError):
        MockProvider(response_prefix=123)
