"""Admin API tests for audit and monitoring observability."""

import asyncio

from httpx import ASGITransport, AsyncClient

from enterprise_ai_data.api import main as api
from enterprise_ai_data.audit import AuditService
from enterprise_ai_data.authorization import DocumentAuthorizationService
from enterprise_ai_data.monitoring import MonitoringService

SERVICE_TOKEN = "test-observability-admin-token"


def call_api(monkeypatch, tmp_path, method, path, token=SERVICE_TOKEN):
    audit = AuditService(tmp_path / "audit.sqlite3")
    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")
    api.app.state.audit_service = audit
    api.app.state.monitoring_service = monitoring

    async def execute():
        monkeypatch.setenv("API_AUTH_TOKEN", SERVICE_TOKEN)
        monkeypatch.setattr(api, "create_provider", lambda settings: object())
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with api.app.router.lifespan_context(api.app):
            async with AsyncClient(
                transport=ASGITransport(app=api.app),
                base_url="http://test",
            ) as client:
                return await client.request(method, path, headers=headers)

    return asyncio.run(execute()), audit, monitoring


def test_audit_events_are_paginated_newest_first(monkeypatch, tmp_path):
    response, audit, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/audit/events?limit=1&offset=0",
    )
    assert response.status_code == 200
    data = response.json()
    assert data["limit"] == 1
    assert data["offset"] == 0
    assert data["total"] >= 1
    assert len(data["events"]) == 1
    assert data["events"][0]["event_type"] == "request.started"
    assert audit.count_events() == data["total"] + 1


def test_audit_pagination_rejects_invalid_values(monkeypatch, tmp_path):
    response, _, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/audit/events?limit=201",
    )
    assert response.status_code == 422


def test_audit_chain_verification_and_tamper_detection(monkeypatch, tmp_path):
    response, audit, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/audit/verify",
    )
    assert response.status_code == 200
    assert response.json() == {"valid": True}

    with audit._connect() as connection:
        connection.execute(
            "UPDATE audit_events SET metadata_json = ? WHERE sequence = 1",
            ('{"tampered":true}',),
        )

    response, _, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/audit/verify",
    )
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "Audit integrity verification failed"


def test_monitoring_summary_and_diagnostics(monkeypatch, tmp_path):
    response, _, monitoring = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/monitoring/summary",
    )
    assert response.status_code == 200
    assert "total_events" in response.json()

    response, _, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/monitoring/diagnostics",
    )
    assert response.status_code == 200
    assert response.json()["schema_version"] == "1.0"
    assert monitoring.summary()["total_events"] >= 1


def test_admin_endpoints_reject_invalid_service_token(monkeypatch, tmp_path):
    response, _, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/audit/events",
        token="invalid-token",
    )
    assert response.status_code == 401


def test_admin_endpoints_reject_user_credential(monkeypatch, tmp_path):
    auth = DocumentAuthorizationService(tmp_path / "principals.sqlite3")
    user_token = auth.create_principal("ordinary-user")
    response, _, _ = call_api(
        monkeypatch,
        tmp_path,
        "GET",
        "/api/v1/admin/monitoring/summary",
        token=user_token,
    )
    assert response.status_code == 401
