"""Local Ollama inference provider."""

import asyncio
import json
import math
import socket
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from enterprise_ai_data.models.contracts import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelResponseError,
    ModelTimeoutError,
    ProviderUnavailableError,
)


class OllamaProvider(ModelProvider):
    """Generate model responses through a local Ollama server."""

    def __init__(
        self,
        base_url: str,
        default_model: str,
        timeout_seconds: float = 60.0,
    ) -> None:
        if not base_url.strip():
            raise ValueError("Ollama base URL must not be empty")
        if not default_model.strip():
            raise ValueError("Ollama default model must not be empty")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("Ollama timeout must be a positive finite number")

        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.timeout_seconds = float(timeout_seconds)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate a response without blocking the async event loop."""
        return await asyncio.to_thread(self._generate_sync, request)

    def _generate_sync(self, request: ModelRequest) -> ModelResponse:
        model = request.model or self.default_model
        options = dict(request.options)
        options.update(
            {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            }
        )

        payload = {
            "model": model,
            "prompt": request.prompt,
            "stream": False,
            "options": options,
        }
        if request.system_prompt is not None:
            payload["system"] = request.system_prompt

        body = json.dumps(payload).encode("utf-8")
        http_request = Request(
            url=f"{self.base_url}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urlopen(http_request, timeout=self.timeout_seconds) as response:
                raw_response = response.read()
        except TimeoutError as exc:
            raise ModelTimeoutError("Ollama inference timed out") from exc
        except HTTPError as exc:
            if exc.code == 404:
                raise ProviderUnavailableError(f"Ollama model '{model}' was not found") from exc
            raise ProviderUnavailableError(f"Ollama returned HTTP {exc.code}") from exc
        except (URLError, ConnectionError, OSError) as exc:
            if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                raise ModelTimeoutError("Ollama inference timed out") from exc
            raise ProviderUnavailableError("Ollama server is unavailable") from exc

        try:
            result = json.loads(raw_response)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ModelResponseError("Ollama returned invalid JSON") from exc

        if not isinstance(result, dict):
            raise ModelResponseError("Ollama response must be a JSON object")

        content = result.get("response")
        response_model = result.get("model")
        done = result.get("done")

        if not isinstance(content, str) or not content.strip():
            raise ModelResponseError("Ollama response content is missing or empty")
        if not isinstance(response_model, str) or not response_model.strip():
            raise ModelResponseError("Ollama response model is missing")
        if not isinstance(done, bool):
            raise ModelResponseError("Ollama response completion flag is invalid")

        metadata = {
            key: value for key, value in result.items() if key not in {"response", "model", "done"}
        }

        return ModelResponse(
            content=content,
            model=response_model,
            provider="ollama",
            done=done,
            metadata=metadata,
        )
