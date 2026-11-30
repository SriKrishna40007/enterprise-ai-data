import asyncio

import httpx

from enterprise_ai_data.api.main import app


def request(method, path, *, token=None, json=None):
    async def make_request():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                return await client.request(method, path, headers=headers, json=json)

    return asyncio.run(make_request())


def test_health_endpoint():
    response = request("GET", "/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "enterprise-ai-data",
    }
    assert response.headers.get("x-request-id")


def test_readiness_endpoint():
    response = request("GET", "/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_protected_route_fails_when_auth_is_not_configured(monkeypatch):
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)

    response = request(
        "POST",
        "/api/v1/queries/validate",
        json={"query": "test query"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "HTTP_ERROR"


def test_protected_route_rejects_invalid_token(monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/queries/validate",
        token="wrong-secret",
        json={"query": "test query"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "HTTP_ERROR"


def test_query_validation_success(monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/queries/validate",
        token="test-secret",
        json={"query": "find relevant documents"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "valid": True,
        "query_length": 23,
        "execution": "not_implemented",
    }


def test_query_validation_rejects_empty_query(monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/queries/validate",
        token="test-secret",
        json={"query": ""},
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert all("input" not in item for item in error["details"])


def test_query_validation_rejects_missing_query(monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/queries/validate",
        token="test-secret",
        json={},
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert all("input" not in item for item in error["details"])


def test_application_lifespan_startup_and_shutdown(monkeypatch):
    from enterprise_ai_data.api import main

    monkeypatch.setattr(main, "configure_logging", lambda level: None)

    async def exercise_lifespan():
        async with main.lifespan(app):
            assert app.state.ready is True
        assert app.state.ready is False

    asyncio.run(exercise_lifespan())


def test_model_generate_with_mock_provider(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/models/generate",
        token="test-secret",
        json={
            "prompt": "Explain least privilege",
            "temperature": 0.2,
            "max_tokens": 128,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "content": "Mock response: Explain least privilege",
        "model": "mock-model",
        "provider": "mock",
        "done": True,
        "metadata": {"deterministic": True},
    }


def test_model_generate_rejects_missing_authentication(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)

    response = request(
        "POST",
        "/api/v1/models/generate",
        json={"prompt": "Hello"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "HTTP_ERROR"


def test_model_generate_rejects_invalid_token(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/models/generate",
        token="wrong-secret",
        json={"prompt": "Hello"},
    )

    assert response.status_code == 401


def test_model_generate_validates_request(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    response = request(
        "POST",
        "/api/v1/models/generate",
        token="test-secret",
        json={"prompt": "", "temperature": 3},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_model_generate_maps_provider_errors(monkeypatch):
    from enterprise_ai_data.api import main
    from enterprise_ai_data.models import (
        ModelResponseError,
        ModelTimeoutError,
        ProviderUnavailableError,
    )

    cases = [
        (ModelTimeoutError("internal timeout detail"), 504),
        (ProviderUnavailableError("internal connection detail"), 503),
        (ModelResponseError("internal response detail"), 502),
    ]

    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    for error, expected_status in cases:

        class FailingProvider:
            def __init__(self, failure):
                self.failure = failure

            async def generate(self, model_request):
                raise self.failure

        monkeypatch.setattr(
            main,
            "create_provider",
            lambda settings, failure=error: FailingProvider(failure),
        )

        response = request(
            "POST",
            "/api/v1/models/generate",
            token="test-secret",
            json={"prompt": "Test provider failure"},
        )

        assert response.status_code == expected_status
        assert "internal" not in response.text


def _make_test_request():
    from starlette.requests import Request

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "server": ("test", 80),
        "client": ("test", 123),
    }
    request = Request(scope)
    request.state.request_id = "b14-test-request"
    return request


def test_json_formatter_redacts_credentials_from_log_messages():
    import json
    import logging

    from enterprise_ai_data.api.main import JsonFormatter

    record = logging.LogRecord(
        "test",
        logging.ERROR,
        __file__,
        1,
        "api_key=%s Authorization: Bearer %s",
        ("synthetic-api-key", "synthetic-bearer-token"),
        None,
    )

    formatted = JsonFormatter().format(record)

    assert "synthetic-api-key" not in formatted
    assert "synthetic-bearer-token" not in formatted
    assert "[REDACTED]" in json.loads(formatted)["message"]


def test_api_error_response_redacts_nested_sensitive_details():
    from enterprise_ai_data.api.main import error_response

    response = error_response(
        _make_test_request(),
        400,
        "TEST_ERROR",
        "Request failed",
        {
            "context": {
                "password": "synthetic-password",
                "message": "Authorization: Bearer synthetic-error-token",
            }
        },
    )

    body = response.body.decode("utf-8")

    assert "synthetic-password" not in body
    assert "synthetic-error-token" not in body
    assert "[REDACTED]" in body
    assert "b14-test-request" in body


def test_unexpected_exception_handler_does_not_log_exception_message(caplog):
    import asyncio
    import logging

    from enterprise_ai_data.api.main import unexpected_error_handler

    secret_message = "password=synthetic-exception-secret"

    with caplog.at_level(logging.ERROR):
        response = asyncio.run(
            unexpected_error_handler(
                _make_test_request(),
                RuntimeError(secret_message),
            )
        )

    assert response.status_code == 500
    assert secret_message not in caplog.text
    assert "synthetic-exception-secret" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "b14-test-request" in caplog.text


def test_request_audit_correlates_lifecycle_without_storing_query_text(monkeypatch, tmp_path):
    from enterprise_ai_data.audit import AuditService

    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")
    database = tmp_path / "audit.sqlite3"
    service = AuditService(database)

    previous = getattr(app.state, "audit_service", None)
    app.state.audit_service = service

    secret_query = "CONFIDENTIAL-QUERY-DO-NOT-STORE-78421"
    try:
        response = request(
            "POST",
            "/api/v1/queries/validate",
            token="test-secret",
            json={"query": secret_query},
        )
    finally:
        if previous is None:
            del app.state.audit_service
        else:
            app.state.audit_service = previous

    request_id = response.headers["x-request-id"]
    events = service.list_for_request(request_id)

    assert response.status_code == 200
    assert [event.event_type for event in events] == [
        "request.started",
        "request.completed",
    ]
    assert events[0].metadata == {
        "method": "POST",
        "path": "/api/v1/queries/validate",
    }
    assert events[1].metadata["status_code"] == 200
    assert secret_query.encode() not in database.read_bytes()
    assert service.verify_chain() is True


def test_request_audit_records_authorization_denial(monkeypatch, tmp_path):
    from enterprise_ai_data.audit import AuditService

    monkeypatch.setenv("API_AUTH_TOKEN", "expected-test-token")
    database = tmp_path / "denied-audit.sqlite3"
    service = AuditService(database)
    previous = getattr(app.state, "audit_service", None)
    app.state.audit_service = service

    try:
        response = request(
            "POST",
            "/api/v1/queries/validate",
            token="incorrect-test-token",
            json={"query": "do not persist this query"},
        )
    finally:
        if previous is None:
            del app.state.audit_service
        else:
            app.state.audit_service = previous

    events = service.list_for_request(response.headers["x-request-id"])
    assert response.status_code == 401
    assert [event.event_type for event in events] == [
        "request.started",
        "authorization.denied",
        "request.completed",
    ]
    denied = events[1]
    assert denied.authorization_decision == "deny"
    assert denied.metadata["status_code"] == 401
    assert "authorization" not in denied.metadata
    assert b"incorrect-test-token" not in database.read_bytes()
    assert b"do not persist this query" not in database.read_bytes()
    assert service.verify_chain() is True


def test_model_generate_records_privacy_safe_audit_event(monkeypatch, tmp_path):
    from enterprise_ai_data.audit import AuditService

    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("API_AUTH_TOKEN", "test-secret")

    database = tmp_path / "model-audit.sqlite3"
    service = AuditService(database)

    previous = getattr(app.state, "audit_service", None)
    app.state.audit_service = service

    secret_prompt = "PRIVATE-MODEL-PROMPT-DO-NOT-STORE-92841"
    try:
        response = request(
            "POST",
            "/api/v1/models/generate",
            token="test-secret",
            json={
                "prompt": secret_prompt,
                "temperature": 0.2,
                "max_tokens": 128,
            },
        )
    finally:
        if previous is None:
            del app.state.audit_service
        else:
            app.state.audit_service = previous

    assert response.status_code == 200

    request_id = response.headers["x-request-id"]
    events = service.list_for_request(request_id)
    model_event = next(event for event in events if event.event_type == "model.response.completed")

    assert model_event.metadata == {
        "model": "mock-model",
        "provider": "mock",
        "done": True,
    }
    assert secret_prompt.encode() not in database.read_bytes()
    assert service.verify_chain() is True
