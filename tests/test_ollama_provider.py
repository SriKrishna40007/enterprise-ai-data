import asyncio
import json
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

import pytest

from enterprise_ai_data.models import (
    ModelRequest,
    ModelResponseError,
    ModelTimeoutError,
    ProviderUnavailableError,
)
from enterprise_ai_data.models.ollama import OllamaProvider


def make_http_response(payload):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.read.return_value = json.dumps(payload).encode("utf-8")
    return response


def test_ollama_provider_successful_inference():
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434/",
        default_model="llama3.2:3b",
    )
    payload = {
        "model": "llama3.2:3b",
        "response": "Hello from Ollama",
        "done": True,
        "total_duration": 12345,
    }

    with patch(
        "enterprise_ai_data.models.ollama.urlopen",
        return_value=make_http_response(payload),
    ) as mocked_urlopen:
        result = asyncio.run(provider.generate(ModelRequest(prompt="Say hello")))

    assert result.content == "Hello from Ollama"
    assert result.model == "llama3.2:3b"
    assert result.provider == "ollama"
    assert result.done is True
    assert result.metadata == {"total_duration": 12345}
    assert mocked_urlopen.call_args.kwargs["timeout"] == 60.0


def test_ollama_provider_sends_request_configuration():
    provider = OllamaProvider(
        base_url="http://localhost:11434",
        default_model="llama3.2:3b",
    )
    payload = {
        "model": "qwen2.5:3b",
        "response": "Configured response",
        "done": True,
    }

    with patch(
        "enterprise_ai_data.models.ollama.urlopen",
        return_value=make_http_response(payload),
    ) as mocked_urlopen:
        asyncio.run(
            provider.generate(
                ModelRequest(
                    prompt="Explain encryption",
                    model="qwen2.5:3b",
                    system_prompt="Be concise",
                    temperature=0.5,
                    max_tokens=256,
                    options={"top_p": 0.9},
                )
            )
        )

    request = mocked_urlopen.call_args.args[0]
    sent_payload = json.loads(request.data)

    assert request.full_url == "http://localhost:11434/api/generate"
    assert sent_payload["model"] == "qwen2.5:3b"
    assert sent_payload["prompt"] == "Explain encryption"
    assert sent_payload["system"] == "Be concise"
    assert sent_payload["stream"] is False
    assert sent_payload["options"] == {
        "top_p": 0.9,
        "temperature": 0.5,
        "num_predict": 256,
    }


def test_ollama_provider_uses_default_model():
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")
    payload = {
        "model": "llama3.2:3b",
        "response": "Default model response",
        "done": True,
    }

    with patch(
        "enterprise_ai_data.models.ollama.urlopen",
        return_value=make_http_response(payload),
    ) as mocked_urlopen:
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))

    request = mocked_urlopen.call_args.args[0]
    assert json.loads(request.data)["model"] == "llama3.2:3b"


def test_ollama_provider_maps_connection_failure():
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")

    with (
        patch(
            "enterprise_ai_data.models.ollama.urlopen",
            side_effect=URLError(ConnectionRefusedError("refused")),
        ),
        pytest.raises(ProviderUnavailableError),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


def test_ollama_provider_maps_timeout():
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")

    with (
        patch(
            "enterprise_ai_data.models.ollama.urlopen",
            side_effect=TimeoutError("timed out"),
        ),
        pytest.raises(ModelTimeoutError),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


def test_ollama_provider_maps_missing_model():
    provider = OllamaProvider("http://localhost:11434", "missing-model")
    error = HTTPError(
        "http://localhost:11434/api/generate",
        404,
        "Not Found",
        {},
        BytesIO(b"model not found"),
    )

    with (
        patch("enterprise_ai_data.models.ollama.urlopen", side_effect=error),
        pytest.raises(ProviderUnavailableError, match="not found"),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


def test_ollama_provider_maps_other_http_errors():
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")
    error = HTTPError(
        "http://localhost:11434/api/generate",
        500,
        "Server Error",
        {},
        BytesIO(b"internal server error"),
    )

    with (
        patch("enterprise_ai_data.models.ollama.urlopen", side_effect=error),
        pytest.raises(ProviderUnavailableError, match="HTTP 500"),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


def test_ollama_provider_rejects_invalid_json():
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.read.return_value = b"not-json"

    with (
        patch("enterprise_ai_data.models.ollama.urlopen", return_value=response),
        pytest.raises(ModelResponseError, match="invalid JSON"),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"model": "llama3.2:3b", "response": "", "done": True},
        {"model": "llama3.2:3b", "response": "Hello", "done": "yes"},
        {"model": "", "response": "Hello", "done": True},
    ],
)
def test_ollama_provider_rejects_malformed_responses(payload):
    provider = OllamaProvider("http://localhost:11434", "llama3.2:3b")

    with (
        patch(
            "enterprise_ai_data.models.ollama.urlopen",
            return_value=make_http_response(payload),
        ),
        pytest.raises(ModelResponseError),
    ):
        asyncio.run(provider.generate(ModelRequest(prompt="Hello")))


@pytest.mark.parametrize(
    "base_url,model,timeout",
    [
        ("", "llama3.2:3b", 60),
        ("http://localhost:11434", "", 60),
        ("http://localhost:11434", "llama3.2:3b", 0),
        ("http://localhost:11434", "llama3.2:3b", -1),
        ("http://localhost:11434", "llama3.2:3b", float("inf")),
        ("http://localhost:11434", "llama3.2:3b", True),
    ],
)
def test_ollama_provider_rejects_invalid_configuration(base_url, model, timeout):
    with pytest.raises(ValueError):
        OllamaProvider(base_url, model, timeout)
