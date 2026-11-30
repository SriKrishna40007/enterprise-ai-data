import json
import sqlite3

import pytest

from enterprise_ai_data.audit import AuditIntegrityError, AuditService


def test_append_persists_event_and_reopens_database(tmp_path):
    database = tmp_path / "audit.sqlite3"
    service = AuditService(database)

    event = service.append(
        request_id="request-001",
        event_type="answer.completed",
        principal_id="user-001",
        authorization_decision="allow",
        metadata={"model": "local-model", "status": "grounded"},
    )

    reopened = AuditService(database)
    events = reopened.list_for_request("request-001")

    assert len(events) == 1
    assert events[0] == event
    assert reopened.verify_chain() is True


def test_append_redacts_sensitive_metadata(tmp_path):
    service = AuditService(tmp_path / "audit.sqlite3")

    event = service.append(
        request_id="request-redaction",
        event_type="request.completed",
        metadata={
            "api_key": "secret-value-123",
            "contact": "person@example.com",
            "details": "Authorization: Bearer abcdefghijklmnop",
            "safe_status": "completed",
        },
    )

    serialized = json.dumps(event.metadata)

    assert "secret-value-123" not in serialized
    assert "person@example.com" not in serialized
    assert "abcdefghijklmnop" not in serialized
    assert event.metadata["safe_status"] == "completed"


def test_events_form_a_linked_hash_chain(tmp_path):
    service = AuditService(tmp_path / "audit.sqlite3")

    first = service.append(
        request_id="request-chain",
        event_type="request.started",
    )
    second = service.append(
        request_id="request-chain",
        event_type="request.completed",
    )

    assert first.previous_hash == "GENESIS"
    assert second.previous_hash == first.event_hash
    assert service.verify_chain() is True


def test_tampered_event_is_detected(tmp_path):
    database = tmp_path / "audit.sqlite3"
    service = AuditService(database)
    service.append(
        request_id="request-tamper",
        event_type="answer.completed",
        metadata={"status": "grounded"},
    )

    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            UPDATE audit_events
            SET metadata_json = ?
            WHERE request_id = ?
            """,
            ('{"status":"altered"}', "request-tamper"),
        )

    with pytest.raises(AuditIntegrityError):
        service.verify_chain()


def test_request_trace_is_ordered_and_isolated(tmp_path):
    service = AuditService(tmp_path / "audit.sqlite3")

    service.append(request_id="request-a", event_type="auth.allowed")
    service.append(request_id="request-b", event_type="request.started")
    service.append(request_id="request-a", event_type="retrieval.completed")
    service.append(request_id="request-a", event_type="answer.completed")

    events = service.list_for_request("request-a")

    assert [event.event_type for event in events] == [
        "auth.allowed",
        "retrieval.completed",
        "answer.completed",
    ]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"request_id": "", "event_type": "request.started"}, "request_id"),
        ({"request_id": "request-1", "event_type": ""}, "event_type"),
        (
            {
                "request_id": "request-1",
                "event_type": "request.started",
                "metadata": ["not", "a", "mapping"],
            },
            "metadata",
        ),
    ],
)
def test_append_rejects_invalid_input(tmp_path, kwargs, message):
    service = AuditService(tmp_path / "audit.sqlite3")

    with pytest.raises(ValueError, match=message):
        service.append(**kwargs)


def test_list_for_request_rejects_blank_request_id(tmp_path):
    service = AuditService(tmp_path / "audit.sqlite3")

    with pytest.raises(ValueError, match="request_id"):
        service.list_for_request(" ")


def test_workflow_audit_callback_persists_privacy_safe_events(tmp_path):
    from enterprise_ai_data.audit import workflow_audit_callback

    database = tmp_path / "workflow-audit.sqlite3"
    service = AuditService(database)
    callback = workflow_audit_callback(service, "request-workflow-1")

    callback(
        "tool.execution.started",
        {
            "principal_id": "analyst-1",
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "calculate",
            "action_digest": "a" * 64,
        },
    )
    callback(
        "tool.execution.completed",
        {
            "principal_id": "analyst-1",
            "workflow_id": "workflow-1",
            "step_id": "step-1",
            "tool_name": "calculate",
            "action_digest": "a" * 64,
        },
    )

    events = service.list_for_request("request-workflow-1")
    assert [event.event_type for event in events] == [
        "tool.execution.started",
        "tool.execution.completed",
    ]
    assert all(event.principal_id == "analyst-1" for event in events)
    assert all(event.metadata["workflow_id"] == "workflow-1" for event in events)
    assert all("arguments" not in event.metadata for event in events)
    assert all("result" not in event.metadata for event in events)
    assert service.verify_chain() is True
