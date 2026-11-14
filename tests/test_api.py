import asyncio

import httpx

from enterprise_ai_data.api.main import app


def request(method, path, *, token=None, json=None):
    async def make_request():
        transport = httpx.ASGITransport(app=app)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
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
