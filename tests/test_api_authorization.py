"""API-level tests for identity separation and document authorization."""

import asyncio
from dataclasses import dataclass

import pytest
from httpx import ASGITransport, AsyncClient

from enterprise_ai_data.api import main as api_module
from enterprise_ai_data.authorization import DocumentAuthorizationService
from enterprise_ai_data.authorized_ingestion import AuthorizedIngestionService
from enterprise_ai_data.grounding import AnswerCitation, GroundedAnswer
from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.retrieval import RetrievalResponse, RetrievedChunk

SERVICE_TOKEN = "test-service-admin-token"


def request_api(monkeypatch, services, method, path, *, raise_app_exceptions=True, **kwargs):
    """Run one request inside the real FastAPI lifespan."""

    async def execute():
        monkeypatch.setenv("API_AUTH_TOKEN", SERVICE_TOKEN)
        monkeypatch.setattr(api_module, "create_provider", lambda settings: object())
        monkeypatch.setattr(
            api_module,
            "_document_services",
            lambda request: services,
        )

        authorization = services.get("authorization")
        if authorization is None:
            authorized_service = services.get("authorized_ingestion") or services.get(
                "authorized_retrieval"
            )
            authorization = getattr(authorized_service, "authorization", None)

        if authorization is not None:
            monkeypatch.setattr(
                api_module,
                "_authorization_service",
                lambda request: authorization,
            )

        async with api_module.app.router.lifespan_context(api_module.app):
            async with AsyncClient(
                transport=ASGITransport(
                    app=api_module.app,
                    raise_app_exceptions=raise_app_exceptions,
                ),
                base_url="http://test",
            ) as client:
                return await client.request(method, path, **kwargs)

    return asyncio.run(execute())


def test_service_token_provisions_distinct_user_credential(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")

    response = request_api(
        monkeypatch,
        {"authorization": authorization},
        "POST",
        "/api/v1/admin/principals",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
        json={"principal_id": "analyst-1", "roles": ["analyst"]},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["principal_id"] == "analyst-1"
    assert payload["credential"] != SERVICE_TOKEN
    assert authorization.authenticate(payload["credential"]).principal_id == "analyst-1"


def test_principal_provisioning_rejects_user_token_as_service_token(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    user_token = authorization.create_principal("reader-1")

    response = request_api(
        monkeypatch,
        {"authorization": authorization},
        "POST",
        "/api/v1/admin/principals",
        headers={"Authorization": f"Bearer {user_token}"},
        json={"principal_id": "reader-2"},
    )

    assert response.status_code == 401


def test_ingestion_rejects_service_token_as_user_credential(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    ingestion = DocumentIngestionService(tmp_path / "data")
    authorized_ingestion = AuthorizedIngestionService(authorization, ingestion)

    response = request_api(
        monkeypatch,
        {"authorized_ingestion": authorized_ingestion},
        "POST",
        "/api/v1/documents/doc-1/ingest",
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Filename": "policy.txt",
            "Content-Type": "text/plain",
        },
        content=b"Internal policy content",
    )

    assert response.status_code == 401


@dataclass
class RetrievalSpy:
    authorization: DocumentAuthorizationService
    allowed_source_ids: tuple[str, ...] | None = None

    def retrieve(
        self,
        query,
        *,
        credential,
        requested_source_ids=None,
    ):
        principal = self.authorization.authenticate(credential)
        self.allowed_source_ids = self.authorization.authorized_source_ids(
            principal,
            requested_source_ids,
        )
        return RetrievalResponse(results=(), trace=None)


class GroundingStub:
    async def answer(self, question, retrieval):
        return GroundedAnswer(
            answer="There is insufficient authorised evidence.",
            status="insufficient_evidence",
            citations=(),
        )


def test_answer_api_enforces_document_permissions(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    owner_token = authorization.create_principal("document-owner")
    other_token = authorization.create_principal("unrelated-reader")
    authorization.register_document("restricted-policy", "document-owner")

    retrieval = RetrievalSpy(authorization)
    services = {
        "authorized_retrieval": retrieval,
        "grounding": GroundingStub(),
    }

    denied = request_api(
        monkeypatch,
        services,
        "POST",
        "/api/v1/answers",
        headers={"Authorization": f"Bearer {other_token}"},
        json={"query": "What does the restricted policy say?"},
    )

    assert denied.status_code == 200
    assert retrieval.allowed_source_ids == ()

    permitted = request_api(
        monkeypatch,
        services,
        "POST",
        "/api/v1/answers",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"query": "What does the restricted policy say?"},
    )

    assert permitted.status_code == 200
    assert retrieval.allowed_source_ids == ("restricted-policy",)


@pytest.mark.parametrize(
    "path,method,kwargs",
    [
        (
            "/api/v1/answers",
            "POST",
            {"json": {"query": "Find a policy"}},
        ),
        (
            "/api/v1/documents/doc-1/ingest",
            "POST",
            {"headers": {"X-Filename": "policy.txt"}, "content": b"policy"},
        ),
    ],
)
def test_document_routes_reject_missing_user_credentials(
    monkeypatch, tmp_path, path, method, kwargs
):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    ingestion = DocumentIngestionService(tmp_path / "data")
    services = {
        "authorized_ingestion": AuthorizedIngestionService(authorization, ingestion),
        "authorized_retrieval": RetrievalSpy(authorization),
        "grounding": GroundingStub(),
    }

    response = request_api(
        monkeypatch,
        services,
        method,
        path,
        **kwargs,
    )

    assert response.status_code == 401


def _approval_api_request(
    monkeypatch,
    authorization,
    approval_service,
    method,
    path,
    **kwargs,
):
    """Exercise approval routes through the real FastAPI lifespan."""
    monkeypatch.setattr(
        api_module,
        "_approval_service",
        lambda request: approval_service,
    )
    return request_api(
        monkeypatch,
        {"authorization": authorization},
        method,
        path,
        **kwargs,
    )


def test_approval_api_rejects_missing_and_invalid_user_credentials(monkeypatch, tmp_path):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    missing = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {},
        },
    )
    invalid = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": "Bearer invalid-token"},
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {},
        },
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_approval_api_binds_requester_and_enforces_read_ownership(monkeypatch, tmp_path):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    requester_token = authorization.create_principal("requester-1", ["analyst"])
    other_token = authorization.create_principal("other-user", ["reader"])
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    created = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {"record_id": "record-42"},
            "requester_id": "other-user",
        },
    )

    assert created.status_code == 200
    approval_id = created.json()["approval_id"]
    assert created.json()["requester_id"] == "requester-1"

    owner_read = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "GET",
        f"/api/v1/approvals/{approval_id}",
        headers={"Authorization": f"Bearer {requester_token}"},
    )
    unrelated_read = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "GET",
        f"/api/v1/approvals/{approval_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )

    assert owner_read.status_code == 200
    assert unrelated_read.status_code == 404


def test_approval_api_requires_admin_and_prevents_self_approval(monkeypatch, tmp_path):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    requester_token = authorization.create_principal("requester-1", ["analyst"])
    reader_token = authorization.create_principal("reader-1", ["reader"])
    admin_token = authorization.create_principal("admin-1", ["admin"])
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    created = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {"record_id": "record-42"},
        },
    )
    approval_id = created.json()["approval_id"]

    denied = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{approval_id}/decision",
        headers={"Authorization": f"Bearer {reader_token}"},
        json={"approved": True},
    )
    approved = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{approval_id}/decision",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"approved": True},
    )

    assert created.status_code == 200
    assert denied.status_code == 403
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["decided_by"] == "admin-1"

    admin_own_request = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "workflow_id": "workflow-2",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {"record_id": "record-99"},
        },
    )
    self_decision = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{admin_own_request.json()['approval_id']}/decision",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"approved": True},
    )

    assert admin_own_request.status_code == 200
    assert self_decision.status_code == 403


def test_approval_api_cancellation_enforces_requester_or_admin(monkeypatch, tmp_path):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    requester_token = authorization.create_principal("requester-1", ["analyst"])
    reader_token = authorization.create_principal("reader-1", ["reader"])
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    created = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {"record_id": "record-42"},
        },
    )
    approval_id = created.json()["approval_id"]

    unrelated_cancel = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{approval_id}/cancel",
        headers={"Authorization": f"Bearer {reader_token}"},
    )
    owner_cancel = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{approval_id}/cancel",
        headers={"Authorization": f"Bearer {requester_token}"},
    )

    assert created.status_code == 200
    assert unrelated_cancel.status_code == 403
    assert owner_cancel.status_code == 200
    assert owner_cancel.json()["status"] == "cancelled"


def test_approval_api_validates_expiry_and_reports_missing_requests(monkeypatch, tmp_path):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    requester_token = authorization.create_principal("requester-1", ["analyst"])
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    invalid_expiry = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "delete_record",
            "arguments": {},
            "expires_in_seconds": 0,
        },
    )
    missing = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "GET",
        "/api/v1/approvals/unknown-approval-id",
        headers={"Authorization": f"Bearer {requester_token}"},
    )

    assert invalid_expiry.status_code == 422
    assert missing.status_code == 404


@pytest.mark.parametrize("invalid_value", ["true", 1])
def test_approval_decision_rejects_non_boolean_values(monkeypatch, tmp_path, invalid_value):
    from enterprise_ai_data.approvals import ApprovalService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    requester_token = authorization.create_principal("requester-1", ["analyst"])
    admin_token = authorization.create_principal("admin-1", ["admin"])
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    created = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": "workflow-strict-bool",
            "step_id": "step-1",
            "tool_name": "restricted_action",
            "arguments": {},
        },
    )
    assert created.status_code == 200

    response = _approval_api_request(
        monkeypatch,
        authorization,
        service,
        "POST",
        f"/api/v1/approvals/{created.json()['approval_id']}/decision",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"approved": invalid_value},
    )

    assert response.status_code == 422
    assert service.get(created.json()["approval_id"]).status.value == "pending"


def test_answer_api_returns_controlled_503_without_local_embedding_model(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    user_token = authorization.create_principal("reader-without-model")

    monkeypatch.delenv("EMBEDDING_MODEL_PATH", raising=False)

    response = request_api(
        monkeypatch,
        {"authorization": authorization},
        "POST",
        "/api/v1/answers",
        headers={"Authorization": f"Bearer {user_token}"},
        json={"query": "Find a policy"},
    )

    assert response.status_code == 503
    assert "EMBEDDING_MODEL_PATH" in response.json()["error"]["message"]


def test_answer_route_persists_privacy_safe_audit_trace(monkeypatch, tmp_path):
    """Answer route events are correlated and never persist the submitted query."""
    import enterprise_ai_data.api.main as api_module
    from enterprise_ai_data.audit import AuditService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    token = authorization.create_principal("audit-reader")
    retrieval = RetrievalSpy(authorization)
    services = {
        "authorized_retrieval": retrieval,
        "grounding": GroundingStub(),
    }
    database = tmp_path / "audit.sqlite3"
    audit = AuditService(database)
    monkeypatch.setattr(api_module, "_audit_service", lambda request: audit)

    secret_query = "PRIVATE-ANSWER-QUERY-MUST-NOT-BE-AUDITED-93841"
    response = request_api(
        monkeypatch,
        services,
        "POST",
        "/api/v1/answers",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": secret_query},
    )

    assert response.status_code == 200
    events = audit.list_for_request(response.headers["x-request-id"])
    assert [event.event_type for event in events] == [
        "request.started",
        "authorization.answer",
        "retrieval.completed",
        "answer.completed",
        "request.completed",
    ]

    retrieval_event = next(event for event in events if event.event_type == "retrieval.completed")
    answer_event = next(event for event in events if event.event_type == "answer.completed")
    assert retrieval_event.authorization_decision == "allow"
    assert retrieval_event.principal_id == "audit-reader"
    assert retrieval_event.metadata["candidate_count"] == 0
    assert answer_event.metadata["status"] == "insufficient_evidence"

    assert secret_query.encode("utf-8") not in database.read_bytes()
    assert audit.verify_chain() is True


def test_grounded_answer_persists_complete_privacy_safe_audit_trace(monkeypatch, tmp_path):
    """A successful answer is reconstructable without storing private text."""
    import enterprise_ai_data.api.main as api_module
    from enterprise_ai_data.audit import AuditService
    from enterprise_ai_data.retrieval import (
        RetrievalTrace,
    )

    class EvidenceRetrievalSpy(RetrievalSpy):
        def retrieve(
            self,
            query,
            *,
            credential,
            requested_source_ids=None,
        ):
            principal = self.authorization.authenticate(credential)
            self.allowed_source_ids = self.authorization.authorized_source_ids(
                principal,
                requested_source_ids,
            )
            chunk = RetrievedChunk(
                source_id="approved-policy",
                record_id="policy-record-v1",
                chunk_id="policy-chunk-01",
                chunk_index=0,
                text="The retention period is 90 days.",
                section_heading="Retention",
                semantic_score=0.95,
                lexical_score=1.0,
                relevance_score=0.97,
                content_sha256="a" * 64,
                parser_version="parser-v1",
                contract_version="contract-v1",
                chunking_version="chunker-v1",
            )
            return RetrievalResponse(
                results=(chunk,),
                trace=RetrievalTrace(
                    candidates_considered=3,
                    selected_source_ids=("approved-policy",),
                    selected_chunk_ids=("policy-chunk-01",),
                ),
            )

    class GroundedSuccessStub:
        async def answer(self, question, retrieval):
            return GroundedAnswer(
                answer="The retention period is 90 days. [policy-chunk-01]",
                status="grounded",
                citations=(
                    AnswerCitation(
                        source_id="approved-policy",
                        record_id="policy-record-v1",
                        chunk_id="policy-chunk-01",
                        content_sha256="a" * 64,
                        parser_version="parser-v1",
                        contract_version="contract-v1",
                        chunking_version="chunker-v1",
                    ),
                ),
                model="local-test-model",
                provider="local-test-provider",
            )

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    token = authorization.create_principal("audit-reader")
    retrieval = EvidenceRetrievalSpy(authorization)
    services = {
        "authorized_retrieval": retrieval,
        "grounding": GroundedSuccessStub(),
    }
    database = tmp_path / "successful-answer-audit.sqlite3"
    audit = AuditService(database)
    monkeypatch.setattr(api_module, "_audit_service", lambda request: audit)

    secret_query = "PRIVATE-GROUNDED-QUERY-93841"
    secret_answer = "PRIVATE-GROUNDED-ANSWER-93841"

    response = request_api(
        monkeypatch,
        services,
        "POST",
        "/api/v1/answers",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": secret_query},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "grounded"

    request_id = response.headers["x-request-id"]
    events = audit.list_for_request(request_id)

    assert [event.event_type for event in events] == [
        "request.started",
        "authorization.answer",
        "retrieval.completed",
        "answer.completed",
        "request.completed",
    ]

    authorization_event = events[1]
    retrieval_event = events[2]
    answer_event = events[3]

    assert authorization_event.principal_id == "audit-reader"
    assert authorization_event.authorization_decision == "allow"

    assert retrieval_event.principal_id == "audit-reader"
    assert retrieval_event.authorization_decision == "allow"
    assert retrieval_event.metadata["candidate_count"] == 3
    assert retrieval_event.metadata["selected_source_ids"] == ["approved-policy"]
    assert retrieval_event.metadata["selected_chunk_ids"] == ["policy-chunk-01"]
    assert retrieval_event.metadata["selected_documents"] == [
        {
            "source_id": "approved-policy",
            "record_id": "policy-record-v1",
            "content_sha256": "a" * 64,
            "parser_version": "parser-v1",
            "contract_version": "contract-v1",
            "chunking_version": "chunker-v1",
        }
    ]

    assert answer_event.principal_id == "audit-reader"
    assert answer_event.metadata["status"] == "grounded"
    assert answer_event.metadata["model"] == "local-test-model"
    assert answer_event.metadata["provider"] == "local-test-provider"
    assert answer_event.metadata["citations"] == [
        {
            "source_id": "approved-policy",
            "record_id": "policy-record-v1",
            "chunk_id": "policy-chunk-01",
            "content_sha256": "a" * 64,
            "parser_version": "parser-v1",
            "contract_version": "contract-v1",
            "chunking_version": "chunker-v1",
        }
    ]

    persisted = database.read_bytes()
    assert secret_query.encode("utf-8") not in persisted
    assert secret_answer.encode("utf-8") not in persisted
    assert audit.verify_chain() is True


def test_operational_metrics_reject_missing_and_invalid_service_tokens(
    monkeypatch,
):
    missing = request_api(
        monkeypatch,
        {},
        "GET",
        "/ops/metrics",
    )
    assert missing.status_code == 401

    invalid = request_api(
        monkeypatch,
        {},
        "GET",
        "/ops/metrics",
        headers={"Authorization": "Bearer invalid-service-token"},
    )
    assert invalid.status_code == 401


def test_operational_metrics_returns_authenticated_summary(monkeypatch, tmp_path):
    from enterprise_ai_data.monitoring import MonitoringService

    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")
    monitoring.record_event(
        component="retrieval",
        operation="search",
        status="failure",
        duration_ms=125.0,
        metadata={"records_in": 3},
    )

    monkeypatch.setattr(
        api_module,
        "_monitoring_service",
        lambda request: monitoring,
    )

    response = request_api(
        monkeypatch,
        {},
        "GET",
        "/ops/metrics",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_events"] == 1
    assert payload["failures"] == 1
    assert payload["components"][0]["component"] == "retrieval"
    assert payload["latest_failures"][0]["operation"] == "search"


class FailingGroundingStub:
    async def answer(self, question, retrieval):
        raise RuntimeError("SENSITIVE-TEST-FAILURE-DO-NOT-PERSIST")


def test_unexpected_answer_failure_is_recorded_with_request_correlation(monkeypatch, tmp_path):
    from enterprise_ai_data.monitoring import MonitoringService

    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    user_token = authorization.create_principal("monitoring-reader")
    retrieval = RetrievalSpy(authorization)
    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")

    monkeypatch.setattr(
        api_module,
        "_monitoring_service",
        lambda request: monitoring,
    )

    response = request_api(
        monkeypatch,
        {
            "authorized_retrieval": retrieval,
            "grounding": FailingGroundingStub(),
        },
        "POST",
        "/api/v1/answers",
        raise_app_exceptions=False,
        headers={"Authorization": f"Bearer {user_token}"},
        json={"query": "controlled monitoring failure test"},
    )

    assert response.status_code == 500

    request_id = response.json()["error"]["request_id"]
    assert request_id

    snapshot = monitoring.export_diagnostics()
    events = snapshot["events"]

    agent_failure = next(
        event
        for event in events
        if event["component"] == "agent"
        and event["operation"] == "grounded_answer_generation"
        and event["status"] == "failure"
    )
    api_failure = next(
        event for event in events if event["component"] == "api" and event["status"] == "failure"
    )

    assert agent_failure["request_id"] == request_id
    assert api_failure["request_id"] == request_id
    assert agent_failure["metadata"] == {"error_type": "RuntimeError"}

    assert "SENSITIVE-TEST-FAILURE-DO-NOT-PERSIST" not in str(snapshot)


def test_approval_and_secure_execution_share_auditable_action_lineage(monkeypatch, tmp_path):
    """Correlate API approval events with consumption and tool execution."""
    import enterprise_ai_data.api.main as api_module
    from enterprise_ai_data.approvals import ApprovalService, ApprovalStatus
    from enterprise_ai_data.audit import AuditService, workflow_audit_callback
    from enterprise_ai_data.authorization import Principal
    from enterprise_ai_data.orchestration import SQLiteWorkflowStore, ToolCall
    from enterprise_ai_data.secure_orchestration import SecureWorkflowEngine
    from enterprise_ai_data.tool_registry import ToolRegistry

    authorization = DocumentAuthorizationService(tmp_path / "lineage-authorization.sqlite3")
    requester_token = authorization.create_principal("lineage-requester", ["analyst"])
    admin_token = authorization.create_principal("lineage-admin", ["admin"])

    approval_service = ApprovalService(tmp_path / "lineage-approvals.sqlite3")
    audit_database = tmp_path / "lineage-audit.sqlite3"
    audit = AuditService(audit_database)
    monkeypatch.setattr(api_module, "_audit_service", lambda request: audit)

    secret_record_id = "PRIVATE-APPROVAL-ACTION-RECORD-93841"
    workflow_id = "approval-lineage-workflow"
    requester = Principal("lineage-requester", ("analyst",))

    registry = ToolRegistry()
    registry.register(
        "delete_record",
        lambda arguments: {"deleted": True},
        allowed_roles={"analyst", "admin"},
        input_schema={
            "type": "object",
            "properties": {"record_id": {"type": "string"}},
            "required": ["record_id"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"deleted": {"type": "boolean"}},
            "required": ["deleted"],
            "additionalProperties": False,
        },
        risk_level="high",
        requires_approval=True,
    )

    engine = SecureWorkflowEngine(
        registry,
        SQLiteWorkflowStore(tmp_path / "lineage-workflows.sqlite3"),
        approval_service=approval_service,
        audit_callback=workflow_audit_callback(audit, "lineage-workflow-execution-request"),
    )
    state = engine.create(
        workflow_id,
        [ToolCall("delete_record", {"record_id": secret_record_id})],
        principal=requester,
    )
    step = state.steps[0]

    created = _approval_api_request(
        monkeypatch,
        authorization,
        approval_service,
        "POST",
        "/api/v1/approvals",
        headers={"Authorization": f"Bearer {requester_token}"},
        json={
            "workflow_id": workflow_id,
            "step_id": step.step_id,
            "tool_name": "delete_record",
            "arguments": {"record_id": secret_record_id},
        },
    )
    assert created.status_code == 200
    approval_id = created.json()["approval_id"]
    approval = approval_service.get(approval_id)

    decided = _approval_api_request(
        monkeypatch,
        authorization,
        approval_service,
        "POST",
        f"/api/v1/approvals/{approval_id}/decision",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"approved": True},
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == ApprovalStatus.APPROVED.value

    result = engine.run(
        workflow_id,
        principal=requester,
        approval_ids={step.step_id: approval_id},
    )

    assert result.status.value == "completed"
    assert approval_service.get(approval_id).status is ApprovalStatus.CONSUMED

    request_events = audit.list_for_request(created.headers["x-request-id"])
    decision_events = audit.list_for_request(decided.headers["x-request-id"])
    execution_events = audit.list_for_request("lineage-workflow-execution-request")

    requested = next(event for event in request_events if event.event_type == "approval.requested")
    decision = next(event for event in decision_events if event.event_type == "approval.decided")
    consumed = next(event for event in execution_events if event.event_type == "approval.consumed")

    assert requested.metadata["approval_id"] == approval_id
    assert requested.metadata["workflow_id"] == workflow_id
    assert requested.metadata["step_id"] == step.step_id
    assert requested.metadata["action_digest"] == approval.action_digest

    assert decision.metadata["approval_id"] == approval_id
    assert decision.metadata["action_digest"] == approval.action_digest
    assert decision.metadata["status"] == ApprovalStatus.APPROVED.value

    assert consumed.metadata["approval_id"] == approval_id
    assert consumed.metadata["workflow_id"] == workflow_id
    assert consumed.metadata["step_id"] == step.step_id
    assert consumed.metadata["action_digest"] == approval.action_digest

    tool_events = [
        event
        for event in execution_events
        if event.event_type
        in {
            "tool.execution.started",
            "tool.execution.completed",
        }
    ]
    assert [event.event_type for event in tool_events] == [
        "tool.execution.started",
        "tool.execution.completed",
    ]
    for event in tool_events:
        assert event.metadata["approval_id"] == approval_id
        assert event.metadata["action_digest"] == approval.action_digest

    # Request, decision and execution use separate request IDs but share
    # stable approval/workflow/action identifiers.
    assert (
        len(
            {
                created.headers["x-request-id"],
                decided.headers["x-request-id"],
                "lineage-workflow-execution-request",
            }
        )
        == 3
    )

    persisted_audit = audit_database.read_bytes()
    assert secret_record_id.encode("utf-8") not in persisted_audit
    assert audit.verify_chain() is True


def test_session_endpoint_returns_authenticated_identity(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    credential = authorization.create_principal("session-user", roles=["analyst"])

    response = request_api(
        monkeypatch,
        {"authorization": authorization},
        "GET",
        "/api/v1/session",
        headers={"Authorization": f"Bearer {credential}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "principal_id": "session-user",
        "roles": ["analyst"],
    }


def test_session_endpoint_rejects_invalid_credential(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")

    response = request_api(
        monkeypatch,
        {"authorization": authorization},
        "GET",
        "/api/v1/session",
        headers={"Authorization": "Bearer invalid-credential"},
    )

    assert response.status_code == 401


class IndexingSpy:
    """Capture indexing requests without loading local model weights."""

    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def index_record(self, record):
        self.calls.append(record)
        if self.fail:
            raise RuntimeError("simulated indexing failure")

        from types import SimpleNamespace

        return SimpleNamespace(
            status="indexed",
            chunk_count=1,
        )


def test_accepted_ingestion_triggers_indexing(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    credential = authorization.create_principal("index-owner")
    ingestion = DocumentIngestionService(tmp_path / "data")
    authorized_ingestion = AuthorizedIngestionService(authorization, ingestion)
    indexer = IndexingSpy()

    monkeypatch.setattr(
        api_module,
        "_indexing_service",
        lambda request: indexer,
    )

    response = request_api(
        monkeypatch,
        {"authorized_ingestion": authorized_ingestion},
        "POST",
        "/api/v1/documents/index-source/ingest",
        headers={
            "Authorization": f"Bearer {credential}",
            "X-Filename": "policy.txt",
            "Content-Type": "text/plain",
        },
        content=b"All remote access requires MFA.",
    )

    assert response.status_code == 200
    assert response.json()["status"] == "accepted"
    assert response.json()["indexing"] == {
        "status": "indexed",
        "chunk_count": 1,
    }
    assert len(indexer.calls) == 1
    assert indexer.calls[0].source_id == "index-source"


def test_rejected_ingestion_skips_indexing(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    credential = authorization.create_principal("rejected-owner")
    ingestion = DocumentIngestionService(tmp_path / "data")
    authorized_ingestion = AuthorizedIngestionService(authorization, ingestion)
    indexer = IndexingSpy()

    monkeypatch.setattr(
        api_module,
        "_indexing_service",
        lambda request: indexer,
    )

    response = request_api(
        monkeypatch,
        {"authorized_ingestion": authorized_ingestion},
        "POST",
        "/api/v1/documents/rejected-source/ingest",
        headers={
            "Authorization": f"Bearer {credential}",
            "X-Filename": "unsupported.pdf",
            "Content-Type": "application/pdf",
        },
        content=b"Not a supported PDF document.",
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["indexing"] == {
        "status": "skipped",
        "chunk_count": 0,
    }
    assert indexer.calls == []


def test_indexing_failure_preserves_bronze_record(monkeypatch, tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    credential = authorization.create_principal("failure-owner")
    ingestion = DocumentIngestionService(tmp_path / "data")
    authorized_ingestion = AuthorizedIngestionService(authorization, ingestion)
    indexer = IndexingSpy(fail=True)

    monkeypatch.setattr(
        api_module,
        "_indexing_service",
        lambda request: indexer,
    )

    response = request_api(
        monkeypatch,
        {"authorized_ingestion": authorized_ingestion},
        "POST",
        "/api/v1/documents/failure-source/ingest",
        headers={
            "Authorization": f"Bearer {credential}",
            "X-Filename": "policy.txt",
            "Content-Type": "text/plain",
        },
        content=b"Security incidents must be reported promptly.",
    )

    assert response.status_code == 503
    assert "stored in Bronze but indexing failed" in response.json()["error"]["message"]

    records = ingestion.list_records("failure-source")
    assert len(records) == 1
    assert records[0]["status"] == "accepted"
    assert len(indexer.calls) == 1
