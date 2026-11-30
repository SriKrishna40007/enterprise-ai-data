"""Authorization and resource-budget boundary for trusted workflow tools."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from time import monotonic
from typing import Any

from enterprise_ai_data.approvals import ApprovalService
from enterprise_ai_data.authorization import Principal
from enterprise_ai_data.orchestration import (
    SQLiteWorkflowStore,
    StepStatus,
    ToolCall,
    WorkflowEngine,
    WorkflowState,
    WorkflowStateError,
    WorkflowValidationError,
)
from enterprise_ai_data.tool_registry import ToolRegistry


class SecureWorkflowEngine:
    """Execute registered tools with current-principal and schema enforcement.

    The caller must obtain Principal from the B09 authentication service.
    This class never treats a caller-supplied role or identifier as a credential.

    Execution deadlines are checked before and after each handler. They cannot
    forcibly terminate a blocking in-process Python handler. Registered handlers
    are trusted application code, not a sandbox for untrusted executable code.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        store: SQLiteWorkflowStore,
        *,
        approval_service: ApprovalService | None = None,
        max_iterations: int = 10,
        max_tool_calls: int = 10,
        max_execution_seconds: float = 30.0,
        audit_callback: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        if not isinstance(registry, ToolRegistry):
            raise ValueError("An explicit ToolRegistry is required")
        if not isinstance(store, SQLiteWorkflowStore):
            raise ValueError("A SQLiteWorkflowStore is required")
        if approval_service is not None and not isinstance(approval_service, ApprovalService):
            raise ValueError("approval_service must be an ApprovalService")

        for name, value in (
            ("max_iterations", max_iterations),
            ("max_tool_calls", max_tool_calls),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")

        if (
            isinstance(max_execution_seconds, bool)
            or not isinstance(max_execution_seconds, (int, float))
            or not math.isfinite(max_execution_seconds)
            or max_execution_seconds <= 0
        ):
            raise ValueError("max_execution_seconds must be a positive finite number")

        if not registry.names():
            raise ValueError("At least one registered tool is required")

        # Freeze the application-controlled allow-list before execution.
        registry.seal()
        self.registry = registry
        self.store = store
        self.approval_service = approval_service
        self.max_iterations = max_iterations
        self.max_tool_calls = max_tool_calls
        self.max_execution_seconds = float(max_execution_seconds)
        if audit_callback is not None and not callable(audit_callback):
            raise ValueError("audit_callback must be callable or None")
        self.audit_callback = audit_callback

    def _emit_tool_audit(
        self,
        event_type: str,
        *,
        principal: Principal,
        workflow_id: str,
        step_id: str,
        tool_name: str,
        action_digest: str,
        approval_id: str | None = None,
        error_type: str | None = None,
    ) -> None:
        if self.audit_callback is None:
            return
        metadata: dict[str, Any] = {
            "principal_id": principal.principal_id,
            "workflow_id": workflow_id,
            "step_id": step_id,
            "tool_name": tool_name,
            "action_digest": action_digest,
        }
        if approval_id is not None:
            metadata["approval_id"] = approval_id
        if error_type is not None:
            metadata["error_type"] = error_type
        self.audit_callback(event_type, metadata)

    @staticmethod
    def _require_principal(principal: Principal) -> None:
        if not isinstance(principal, Principal):
            raise WorkflowValidationError("An authenticated principal is required")

    def _build_engine(
        self,
        *,
        remaining_calls: int,
        deadline: list[float | None] | None,
        workflow_id: str,
        principal: Principal,
        approval_ids: dict[str, str],
        step_id_queues: dict[str, list[str]],
    ) -> WorkflowEngine:
        handlers = {}

        for name in self.registry.names():
            definition = self.registry.get(name)

            def invoke(
                arguments: dict[str, Any],
                *,
                tool_name: str = name,
                handler=definition.handler,
            ) -> Any:
                if deadline is not None:
                    if deadline[0] is None:
                        deadline[0] = monotonic() + self.max_execution_seconds
                    if monotonic() >= deadline[0]:
                        raise WorkflowValidationError("Workflow execution deadline exceeded")

                validated_arguments = self.registry.validate_arguments(tool_name, arguments)

                # Argument validation consumes the same execution budget.
                if deadline is not None and monotonic() >= deadline[0]:
                    raise WorkflowValidationError("Workflow execution deadline exceeded")

                signature = json.dumps(
                    [tool_name, validated_arguments],
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                step_queue = step_id_queues.get(signature, [])
                if not step_queue:
                    raise WorkflowValidationError(
                        "Could not resolve the exact workflow step for tool execution"
                    )
                step_id = step_queue.pop(0)

                definition = self.registry.get(tool_name)
                action_digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()
                approval_context: dict[str, str] = {}

                if definition.requires_approval:
                    if self.approval_service is None:
                        raise WorkflowValidationError(
                            "Restricted tool execution requires an approval service"
                        )
                    approval_id = approval_ids.get(step_id)
                    if not isinstance(approval_id, str) or not approval_id:
                        raise WorkflowValidationError(
                            "Restricted tool execution requires an approval ID"
                        )
                    consumed_approval = self.approval_service.consume(
                        approval_id,
                        workflow_id=workflow_id,
                        step_id=step_id,
                        tool_name=tool_name,
                        arguments=validated_arguments,
                        requester=principal,
                    )
                    # Use the approval service's authoritative action digest.
                    action_digest = consumed_approval.action_digest
                    approval_context["approval_id"] = consumed_approval.approval_id

                audit_context = {
                    "principal": principal,
                    "workflow_id": workflow_id,
                    "step_id": step_id,
                    "tool_name": tool_name,
                    "action_digest": action_digest,
                    **approval_context,
                }
                if approval_context:
                    self._emit_tool_audit("approval.consumed", **audit_context)
                self._emit_tool_audit("tool.execution.started", **audit_context)
                try:
                    result = handler(validated_arguments)
                    if deadline is not None and monotonic() > deadline[0]:
                        raise WorkflowValidationError(
                            "Tool exceeded the workflow execution deadline"
                        )
                    validated_result = self.registry.validate_result(tool_name, result)
                except Exception as exc:
                    self._emit_tool_audit(
                        "tool.execution.failed",
                        **audit_context,
                        error_type=type(exc).__name__,
                    )
                    raise

                self._emit_tool_audit("tool.execution.completed", **audit_context)
                return validated_result

            handlers[name] = invoke

        return WorkflowEngine(
            handlers,
            self.store,
            max_steps=self.max_iterations,
            max_tool_calls=remaining_calls,
            # Do not automatically replay side-effecting tools.
            max_retries=0,
            retryable_exceptions=(),
        )

    def create(
        self,
        workflow_id: str,
        calls: list[ToolCall],
        *,
        principal: Principal,
    ) -> WorkflowState:
        """Authorize and validate every step before persisting a workflow."""
        self._require_principal(principal)

        if not isinstance(calls, list) or not calls:
            raise WorkflowValidationError("A workflow must contain at least one step")
        if len(calls) > self.max_iterations:
            raise WorkflowValidationError("Workflow exceeds configured iteration limit")

        validated_calls = []

        for call in calls:
            if not isinstance(call, ToolCall):
                raise WorkflowValidationError("Every workflow entry must be a ToolCall")

            self.registry.authorize(call.tool_name, principal)
            arguments = self.registry.validate_arguments(call.tool_name, call.arguments)
            validated_calls.append(ToolCall(call.tool_name, arguments))

        engine = self._build_engine(
            remaining_calls=self.max_tool_calls,
            deadline=None,
            workflow_id=workflow_id,
            principal=principal,
            approval_ids={},
            step_id_queues={},
        )
        return engine.create(workflow_id, validated_calls)

    def run(
        self,
        workflow_id: str,
        *,
        principal: Principal,
        retry_interrupted: bool = False,
        approval_ids: dict[str, str] | None = None,
    ) -> WorkflowState:
        """Re-authorize each step and enforce cumulative call and time budgets."""
        self._require_principal(principal)

        state = self.store.load(workflow_id)
        if approval_ids is None:
            approval_ids = {}
        if not isinstance(approval_ids, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in approval_ids.items()
        ):
            raise WorkflowValidationError("approval_ids must map step IDs to approval IDs")

        # Recheck access at execution time, not only at workflow creation.
        for step in state.steps:
            self.registry.authorize(step.tool_name, principal)
            self.registry.validate_arguments(step.tool_name, step.arguments)

        calls_used = sum(step.attempts for step in state.steps)
        remaining_calls = self.max_tool_calls - calls_used

        if remaining_calls <= 0:
            raise WorkflowStateError("Workflow tool-call budget is exhausted")

        deadline: list[float | None] = [None]
        step_id_queues: dict[str, list[str]] = {}
        for step in state.steps:
            if step.status is StepStatus.COMPLETED:
                continue
            signature = json.dumps(
                [step.tool_name, step.arguments],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            step_id_queues.setdefault(signature, []).append(step.step_id)

        engine = self._build_engine(
            remaining_calls=remaining_calls,
            deadline=deadline,
            workflow_id=workflow_id,
            principal=principal,
            approval_ids=approval_ids,
            step_id_queues=step_id_queues,
        )
        return engine.run(
            workflow_id,
            retry_interrupted=retry_interrupted,
        )
