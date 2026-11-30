import time

import pytest

from enterprise_ai_data.authorization import Principal
from enterprise_ai_data.orchestration import (
    SQLiteWorkflowStore,
    StepStatus,
    ToolCall,
    WorkflowStateError,
    WorkflowStatus,
    WorkflowValidationError,
)
from enterprise_ai_data.secure_orchestration import SecureWorkflowEngine
from enterprise_ai_data.tool_registry import (
    ToolNotFoundError,
    ToolPermissionError,
    ToolRegistry,
    ToolRegistryError,
    ToolSchemaError,
)

INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "value": {"type": "integer", "minimum": 0, "maximum": 100},
    },
    "required": ["value"],
    "additionalProperties": False,
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "result": {"type": "integer"},
    },
    "required": ["result"],
    "additionalProperties": False,
}


def make_engine(tmp_path, handler=None, **limits):
    registry = ToolRegistry()
    registry.register(
        "calculate",
        handler or (lambda arguments: {"result": arguments["value"] * 2}),
        allowed_roles={"analyst", "admin"},
        input_schema=INPUT_SCHEMA,
        output_schema=OUTPUT_SCHEMA,
    )
    store = SQLiteWorkflowStore(tmp_path / "secure-workflows.sqlite3")
    return SecureWorkflowEngine(registry, store, **limits), store


def test_authorized_principal_can_execute_registered_tool(tmp_path):
    engine, _ = make_engine(tmp_path)
    principal = Principal("analyst-1", ("analyst",))

    engine.create(
        "secure-1",
        [ToolCall("calculate", {"value": 21})],
        principal=principal,
    )
    result = engine.run("secure-1", principal=principal)

    assert result.status is WorkflowStatus.COMPLETED
    assert result.steps[0].result == {"result": 42}


def test_reader_cannot_create_workflow_using_analyst_tool(tmp_path):
    engine, _ = make_engine(tmp_path)

    with pytest.raises(ToolPermissionError):
        engine.create(
            "secure-denied",
            [ToolCall("calculate", {"value": 5})],
            principal=Principal("reader-1", ("reader",)),
        )


def test_permissions_are_rechecked_at_execution_time(tmp_path):
    engine, _ = make_engine(tmp_path)
    analyst = Principal("analyst-1", ("analyst",))
    reader = Principal("analyst-1", ("reader",))

    engine.create(
        "secure-recheck",
        [ToolCall("calculate", {"value": 5})],
        principal=analyst,
    )

    with pytest.raises(ToolPermissionError):
        engine.run("secure-recheck", principal=reader)


def test_unregistered_tool_is_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)

    with pytest.raises(ToolNotFoundError):
        engine.create(
            "secure-unknown",
            [ToolCall("shell", {"command": "whoami"})],
            principal=Principal("admin-1", ("admin",)),
        )


def test_malformed_arguments_are_rejected_before_persistence(tmp_path):
    engine, store = make_engine(tmp_path)

    with pytest.raises(ToolSchemaError):
        engine.create(
            "secure-invalid",
            [ToolCall("calculate", {"value": "not-an-integer"})],
            principal=Principal("analyst-1", ("analyst",)),
        )

    with pytest.raises(WorkflowStateError, match="does not exist"):
        store.load("secure-invalid")


def test_invalid_tool_output_fails_without_retry(tmp_path):
    calls = []

    def invalid_output(arguments):
        calls.append(1)
        return {"result": "not-an-integer"}

    engine, _ = make_engine(tmp_path, invalid_output, max_tool_calls=5)

    engine.create(
        "secure-output",
        [ToolCall("calculate", {"value": 5})],
        principal=Principal("analyst-1", ("analyst",)),
    )
    result = engine.run(
        "secure-output",
        principal=Principal("analyst-1", ("analyst",)),
    )

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.FAILED
    assert result.steps[0].error == "ToolSchemaError"
    assert calls == [1]


def test_iteration_limit_is_enforced(tmp_path):
    engine, _ = make_engine(tmp_path, max_iterations=1)
    principal = Principal("analyst-1", ("analyst",))

    with pytest.raises(WorkflowValidationError, match="iteration limit"):
        engine.create(
            "secure-iterations",
            [
                ToolCall("calculate", {"value": 1}),
                ToolCall("calculate", {"value": 2}),
            ],
            principal=principal,
        )


def test_tool_call_budget_is_enforced(tmp_path):
    calls = []
    engine, _ = make_engine(
        tmp_path,
        lambda arguments: calls.append(1) or {"result": arguments["value"]},
        max_tool_calls=1,
    )
    principal = Principal("analyst-1", ("analyst",))

    engine.create(
        "secure-call-limit",
        [
            ToolCall("calculate", {"value": 1}),
            ToolCall("calculate", {"value": 2}),
        ],
        principal=principal,
    )
    result = engine.run("secure-call-limit", principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.COMPLETED
    assert result.steps[1].status is StepStatus.FAILED
    assert len(calls) == 1


def test_tool_call_budget_counts_persisted_attempts(tmp_path):
    engine, store = make_engine(tmp_path, max_tool_calls=1)
    principal = Principal("analyst-1", ("analyst",))

    state = engine.create(
        "secure-resume-budget",
        [ToolCall("calculate", {"value": 1})],
        principal=principal,
    )
    state.status = WorkflowStatus.INTERRUPTED
    state.steps[0].status = StepStatus.INTERRUPTED
    state.steps[0].attempts = 1
    store.save(state)

    with pytest.raises(WorkflowStateError, match="budget is exhausted"):
        engine.run(
            "secure-resume-budget",
            principal=principal,
            retry_interrupted=True,
        )


def test_execution_deadline_detects_overrun_after_handler_returns(tmp_path):
    calls = []

    def slow_handler(arguments):
        calls.append(1)
        time.sleep(0.02)
        return {"result": arguments["value"]}

    engine, _ = make_engine(
        tmp_path,
        slow_handler,
        max_execution_seconds=0.001,
    )
    principal = Principal("analyst-1", ("analyst",))

    engine.create(
        "secure-deadline",
        [ToolCall("calculate", {"value": 5})],
        principal=principal,
    )
    result = engine.run("secure-deadline", principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.FAILED
    assert calls == [1]


def test_missing_authenticated_principal_is_rejected(tmp_path):
    engine, _ = make_engine(tmp_path)

    with pytest.raises(WorkflowValidationError):
        engine.create(
            "secure-no-principal",
            [ToolCall("calculate", {"value": 5})],
            principal=None,
        )


def test_deadline_expired_during_argument_validation_prevents_handler_start(tmp_path, monkeypatch):
    calls = []
    engine, _ = make_engine(
        tmp_path,
        lambda arguments: calls.append(1) or {"result": arguments["value"]},
        max_execution_seconds=1.0,
    )
    principal = Principal("analyst-1", ("analyst",))

    engine.create(
        "secure-validation-deadline",
        [ToolCall("calculate", {"value": 5})],
        principal=principal,
    )

    clock = [0.0]
    validation_calls = [0]
    original_validate = engine.registry.validate_arguments

    def delayed_validation(name, arguments):
        validation_calls[0] += 1
        if validation_calls[0] >= 2:
            clock[0] = 2.0
        return original_validate(name, arguments)

    monkeypatch.setattr(engine.registry, "validate_arguments", delayed_validation)
    monkeypatch.setattr(
        "enterprise_ai_data.secure_orchestration.monotonic",
        lambda: clock[0],
    )

    result = engine.run(
        "secure-validation-deadline",
        principal=principal,
    )

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.FAILED
    assert calls == []


def test_secure_engine_seals_registry_after_construction(tmp_path):
    engine, _ = make_engine(tmp_path)

    with pytest.raises(ToolRegistryError, match="sealed"):
        engine.registry.register(
            "late-tool",
            lambda arguments: {"result": 1},
            allowed_roles={"analyst"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
        )


def make_restricted_engine(
    tmp_path,
    handler,
    *,
    with_approval_service=True,
    risk_level="high",
    requires_approval=None,
):
    from enterprise_ai_data.approvals import ApprovalService

    registry = ToolRegistry()
    registry.register(
        "delete_record",
        handler,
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
        risk_level=risk_level,
        requires_approval=requires_approval,
    )
    store = SQLiteWorkflowStore(tmp_path / "restricted-workflows.sqlite3")
    approval_service = (
        ApprovalService(tmp_path / "approvals.sqlite3") if with_approval_service else None
    )
    return (
        SecureWorkflowEngine(registry, store, approval_service=approval_service),
        approval_service,
    )


def test_restricted_handler_never_runs_without_approval(tmp_path):
    calls = []
    engine, _ = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
    )
    principal = Principal("analyst-1", ("analyst",))
    state = engine.create(
        "restricted-no-approval",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=principal,
    )

    result = engine.run(state.workflow_id, principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert calls == []


def test_restricted_handler_runs_only_after_exact_approval(tmp_path):
    from enterprise_ai_data.approvals import ApprovalStatus

    calls = []
    engine, approvals = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
    )
    requester = Principal("analyst-1", ("analyst",))
    approver = Principal("admin-1", ("admin",))
    state = engine.create(
        "restricted-approved",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=requester,
    )
    step = state.steps[0]
    approval = approvals.request(
        workflow_id=state.workflow_id,
        step_id=step.step_id,
        tool_name=step.tool_name,
        arguments=step.arguments,
        requester=requester,
    )
    approvals.decide(approval.approval_id, approver=approver, approved=True)

    result = engine.run(
        state.workflow_id,
        principal=requester,
        approval_ids={step.step_id: approval.approval_id},
    )

    assert result.status is WorkflowStatus.COMPLETED
    assert result.steps[0].result == {"deleted": True}
    assert calls == [{"record_id": "record-1"}]
    assert approvals.get(approval.approval_id).status is ApprovalStatus.CONSUMED


def test_restricted_handler_never_runs_with_approval_for_another_action(tmp_path):
    calls = []
    engine, approvals = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
    )
    requester = Principal("analyst-1", ("analyst",))
    approver = Principal("admin-1", ("admin",))
    state = engine.create(
        "restricted-altered",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=requester,
    )
    step = state.steps[0]
    approval = approvals.request(
        workflow_id=state.workflow_id,
        step_id=step.step_id,
        tool_name=step.tool_name,
        arguments={"record_id": "record-OTHER"},
        requester=requester,
    )
    approvals.decide(approval.approval_id, approver=approver, approved=True)

    result = engine.run(
        state.workflow_id,
        principal=requester,
        approval_ids={step.step_id: approval.approval_id},
    )

    assert result.status is WorkflowStatus.FAILED
    assert calls == []


def test_restricted_handler_never_runs_without_approval_service(tmp_path):
    calls = []
    engine, _ = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
        with_approval_service=False,
    )
    principal = Principal("analyst-1", ("analyst",))
    state = engine.create(
        "restricted-no-service",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=principal,
    )

    result = engine.run(state.workflow_id, principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert calls == []


def test_high_risk_tool_requires_approval_metadata_at_registration(tmp_path):
    registry = ToolRegistry()
    with pytest.raises(ToolRegistryError, match="Risk level"):
        registry.register(
            "invalid-risk",
            lambda arguments: {"result": 1},
            allowed_roles={"admin"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
            risk_level="unrestricted",
        )


def test_explicit_medium_risk_approval_policy_blocks_execution(tmp_path):
    calls = []
    engine, _ = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
        risk_level="medium",
        requires_approval=True,
    )
    principal = Principal("analyst-1", ("analyst",))
    state = engine.create(
        "medium-risk-approval-required",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=principal,
    )

    result = engine.run(state.workflow_id, principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert calls == []


def test_explicit_low_risk_approval_policy_blocks_execution(tmp_path):
    calls = []
    engine, _ = make_restricted_engine(
        tmp_path,
        lambda arguments: calls.append(arguments) or {"deleted": True},
        risk_level="low",
        requires_approval=True,
    )
    principal = Principal("analyst-1", ("analyst",))
    state = engine.create(
        "low-risk-approval-required",
        [ToolCall("delete_record", {"record_id": "record-1"})],
        principal=principal,
    )

    result = engine.run(state.workflow_id, principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert calls == []


def test_tool_execution_emits_privacy_safe_audit_events(tmp_path):
    events = []
    engine, _ = make_engine(
        tmp_path,
        audit_callback=lambda event_type, metadata: events.append((event_type, metadata)),
    )
    principal = Principal("analyst-1", ("analyst",))
    engine.create(
        "audit-success",
        [ToolCall("calculate", {"value": 21})],
        principal=principal,
    )
    result = engine.run("audit-success", principal=principal)

    assert result.status is WorkflowStatus.COMPLETED
    assert [event for event, _ in events] == [
        "tool.execution.started",
        "tool.execution.completed",
    ]
    for _, metadata in events:
        assert metadata["principal_id"] == "analyst-1"
        assert metadata["workflow_id"] == "audit-success"
        assert metadata["tool_name"] == "calculate"
        assert len(metadata["action_digest"]) == 64
        assert "arguments" not in metadata
        assert "result" not in metadata
        assert "value" not in metadata


def test_tool_execution_failure_is_audited_without_error_message(tmp_path):
    events = []

    def failing_handler(arguments):
        raise RuntimeError("sensitive handler detail")

    engine, _ = make_engine(
        tmp_path,
        handler=failing_handler,
        audit_callback=lambda event_type, metadata: events.append((event_type, metadata)),
    )
    principal = Principal("analyst-1", ("analyst",))
    engine.create(
        "audit-failure",
        [ToolCall("calculate", {"value": 7})],
        principal=principal,
    )

    result = engine.run("audit-failure", principal=principal)

    assert result.status is WorkflowStatus.FAILED
    assert [event for event, _ in events] == [
        "tool.execution.started",
        "tool.execution.failed",
    ]
    assert events[-1][1]["error_type"] == "RuntimeError"
    assert "sensitive handler detail" not in repr(events)


@pytest.mark.parametrize("fail", [False, True])
def test_secure_workflow_events_persist_in_request_audit_trace(tmp_path, fail):
    from enterprise_ai_data.audit import AuditService, workflow_audit_callback

    request_id = "request-secure-workflow-1"
    service = AuditService(tmp_path / "audit.sqlite3")
    callback = workflow_audit_callback(service, request_id)

    def handler(arguments):
        if fail:
            raise RuntimeError("sensitive handler detail")
        return {"result": arguments["value"] * 2}

    engine, _ = make_engine(
        tmp_path,
        handler=handler,
        audit_callback=callback,
    )
    principal = Principal("analyst-1", ("analyst",))

    engine.create(
        "persistent-audit-workflow",
        [ToolCall("calculate", {"value": 21})],
        principal=principal,
    )
    result = engine.run(
        "persistent-audit-workflow",
        principal=principal,
    )

    events = service.list_for_request(request_id)
    expected_events = (
        ["tool.execution.started", "tool.execution.failed"]
        if fail
        else ["tool.execution.started", "tool.execution.completed"]
    )

    assert [event.event_type for event in events] == expected_events
    assert result.status is (WorkflowStatus.FAILED if fail else WorkflowStatus.COMPLETED)

    for event in events:
        assert event.principal_id == "analyst-1"
        assert event.metadata["workflow_id"] == "persistent-audit-workflow"
        assert event.metadata["tool_name"] == "calculate"
        assert len(event.metadata["action_digest"]) == 64
        assert "arguments" not in event.metadata
        assert "result" not in event.metadata
        assert "value" not in event.metadata

    if fail:
        assert events[-1].metadata["error_type"] == "RuntimeError"

    audit_bytes = (tmp_path / "audit.sqlite3").read_bytes()
    assert b"sensitive handler detail" not in audit_bytes
    assert b'"value":21' not in audit_bytes
    assert service.verify_chain()
