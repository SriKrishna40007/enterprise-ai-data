"""Deterministic, bounded agent workflow orchestration."""

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from time import sleep as _sleep
from typing import Any


class WorkflowError(Exception):
    """Base workflow orchestration error."""


class WorkflowValidationError(WorkflowError):
    """Raised when a workflow definition is invalid."""


class WorkflowStateError(WorkflowError):
    """Raised when a workflow cannot safely transition or resume."""


class WorkflowStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class ToolCall:
    """A request to invoke one registered tool."""

    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class WorkflowStep:
    """Persisted execution state for one tool invocation."""

    step_id: str
    tool_name: str
    arguments: dict[str, Any]
    status: StepStatus = StepStatus.PENDING
    attempts: int = 0
    result: Any = None
    error: str | None = None


@dataclass
class WorkflowState:
    """Complete serializable state for a deterministic workflow."""

    workflow_id: str
    status: WorkflowStatus
    steps: list[WorkflowStep]
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json_value(value: Any, label: str) -> Any:
    """Validate that a value can be safely represented as JSON data."""
    try:
        encoded = json.dumps(value, allow_nan=False)
        return json.loads(encoded)
    except (TypeError, ValueError, OverflowError) as exc:
        raise WorkflowValidationError(f"{label} must contain JSON-compatible data") from exc


class SQLiteWorkflowStore:
    """Persist workflow state as JSON in a local SQLite database."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def save(self, state: WorkflowState) -> None:
        payload = {
            "workflow_id": state.workflow_id,
            "status": state.status.value,
            "steps": [
                {
                    **asdict(step),
                    "status": step.status.value,
                }
                for step in state.steps
            ],
            "created_at": state.created_at,
            "updated_at": state.updated_at,
        }
        encoded = json.dumps(payload, allow_nan=False)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO workflows (workflow_id, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(workflow_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state.workflow_id, encoded, state.updated_at),
            )

    def create(self, state: WorkflowState) -> None:
        """Insert a workflow without replacing an existing identity."""
        payload = {
            "workflow_id": state.workflow_id,
            "status": state.status.value,
            "steps": [{**asdict(step), "status": step.status.value} for step in state.steps],
            "created_at": state.created_at,
            "updated_at": state.updated_at,
        }
        encoded = json.dumps(payload, allow_nan=False)
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO workflows (workflow_id, state_json, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (state.workflow_id, encoded, state.updated_at),
                )
        except sqlite3.IntegrityError as exc:
            raise WorkflowStateError("Workflow ID already exists") from exc

    def load(self, workflow_id: str) -> WorkflowState:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM workflows WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()

        if row is None:
            raise WorkflowStateError("Workflow does not exist")

        try:
            payload = json.loads(row["state_json"])
            steps = [
                WorkflowStep(
                    step_id=item["step_id"],
                    tool_name=item["tool_name"],
                    arguments=item["arguments"],
                    status=StepStatus(item["status"]),
                    attempts=item["attempts"],
                    result=item["result"],
                    error=item["error"],
                )
                for item in payload["steps"]
            ]
            state = WorkflowState(
                workflow_id=payload["workflow_id"],
                status=WorkflowStatus(payload["status"]),
                steps=steps,
                created_at=payload["created_at"],
                updated_at=payload["updated_at"],
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise WorkflowStateError("Stored workflow state is invalid") from exc

        # A process may have stopped after persisting RUNNING but before
        # persisting the tool result. Never silently replay that invocation.
        changed = False
        for step in state.steps:
            if step.status is StepStatus.RUNNING:
                step.status = StepStatus.INTERRUPTED
                step.error = "Execution interrupted before result was recorded"
                changed = True

        if state.status is WorkflowStatus.RUNNING and changed:
            state.status = WorkflowStatus.INTERRUPTED

        if changed:
            state.updated_at = _now()
            self.save(state)

        return state


class WorkflowEngine:
    """Execute deterministic workflows using an explicit in-process tool map."""

    def __init__(
        self,
        tools: dict[str, Callable[[dict[str, Any]], Any]],
        store: SQLiteWorkflowStore,
        *,
        max_steps: int = 10,
        max_tool_calls: int = 10,
        max_retries: int = 1,
        retryable_exceptions: tuple[type[Exception], ...] = (
            TimeoutError,
            ConnectionError,
        ),
        retry_initial_delay_seconds: float = 0.1,
        retry_backoff_multiplier: float = 2.0,
        retry_max_delay_seconds: float = 5.0,
        sleeper: Callable[[float], None] = _sleep,
    ) -> None:
        if not isinstance(tools, dict) or not tools:
            raise ValueError("At least one registered tool is required")
        if any(not isinstance(name, str) or not name.strip() for name in tools):
            raise ValueError("Tool names must be non-empty strings")
        if any(not callable(tool) for tool in tools.values()):
            raise ValueError("Every registered tool must be callable")
        for name, value in (
            ("max_steps", max_steps),
            ("max_tool_calls", max_tool_calls),
            ("max_retries", max_retries),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if max_steps == 0 or max_tool_calls == 0:
            raise ValueError("Step and tool-call limits must be positive")
        if not isinstance(retryable_exceptions, tuple) or any(
            not isinstance(error_type, type) or not issubclass(error_type, Exception)
            for error_type in retryable_exceptions
        ):
            raise ValueError("retryable_exceptions must contain Exception types")

        self.tools = dict(tools)
        self.store = store
        self.max_steps = max_steps
        self.max_tool_calls = max_tool_calls
        self.max_retries = max_retries
        self.retryable_exceptions = retryable_exceptions

        for name, value in (
            ("retry_initial_delay_seconds", retry_initial_delay_seconds),
            ("retry_backoff_multiplier", retry_backoff_multiplier),
            ("retry_max_delay_seconds", retry_max_delay_seconds),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative finite number")
        if retry_backoff_multiplier < 1:
            raise ValueError("retry_backoff_multiplier must be at least 1")
        if not callable(sleeper):
            raise ValueError("sleeper must be callable")

        self.retry_initial_delay_seconds = float(retry_initial_delay_seconds)
        self.retry_backoff_multiplier = float(retry_backoff_multiplier)
        self.retry_max_delay_seconds = float(retry_max_delay_seconds)
        self.sleeper = sleeper

    def create(self, workflow_id: str, calls: list[ToolCall]) -> WorkflowState:
        """Validate and persist a new workflow without executing it."""
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            raise WorkflowValidationError("Workflow ID must be non-empty")
        if not isinstance(calls, list) or not calls:
            raise WorkflowValidationError("A workflow must contain at least one step")
        if len(calls) > self.max_steps:
            raise WorkflowValidationError("Workflow exceeds configured step limit")

        steps: list[WorkflowStep] = []
        for index, call in enumerate(calls, start=1):
            if not isinstance(call, ToolCall):
                raise WorkflowValidationError("Every workflow entry must be a ToolCall")
            if call.tool_name not in self.tools:
                raise WorkflowValidationError(f"Tool is not registered: {call.tool_name}")
            if not isinstance(call.arguments, dict):
                raise WorkflowValidationError("Tool arguments must be a dictionary")
            arguments = _json_value(call.arguments, "Tool arguments")
            steps.append(
                WorkflowStep(
                    step_id=f"{workflow_id}:{index}",
                    tool_name=call.tool_name,
                    arguments=arguments,
                )
            )

        now = _now()
        state = WorkflowState(
            workflow_id=workflow_id,
            status=WorkflowStatus.PENDING,
            steps=steps,
            created_at=now,
            updated_at=now,
        )
        self.store.create(state)
        return state

    def run(
        self,
        workflow_id: str,
        *,
        retry_interrupted: bool = False,
    ) -> WorkflowState:
        """Execute pending steps; interrupted steps require explicit replay."""
        state = self.store.load(workflow_id)

        if state.status in (WorkflowStatus.COMPLETED, WorkflowStatus.FAILED):
            raise WorkflowStateError("Workflow is already terminal")

        if any(step.status is StepStatus.INTERRUPTED for step in state.steps):
            if not retry_interrupted:
                raise WorkflowStateError(
                    "Workflow has interrupted steps; explicit replay is required"
                )
            for step in state.steps:
                if step.status is StepStatus.INTERRUPTED:
                    step.status = StepStatus.PENDING
                    step.error = None

        state.status = WorkflowStatus.RUNNING
        state.updated_at = _now()
        self.store.save(state)

        calls_used = 0
        for step in state.steps:
            if step.status is StepStatus.COMPLETED:
                continue
            if step.status is not StepStatus.PENDING:
                raise WorkflowStateError("Workflow contains a non-runnable step")

            step.status = StepStatus.RUNNING
            step.error = None
            state.updated_at = _now()
            self.store.save(state)

            tool = self.tools.get(step.tool_name)
            if tool is None:
                step.status = StepStatus.FAILED
                step.error = "Registered tool is unavailable"
                state.status = WorkflowStatus.FAILED
                state.updated_at = _now()
                self.store.save(state)
                return state

            succeeded = False
            retry_delay = min(
                self.retry_initial_delay_seconds,
                self.retry_max_delay_seconds,
            )
            for attempt in range(self.max_retries + 1):
                if calls_used >= self.max_tool_calls:
                    step.status = StepStatus.FAILED
                    step.error = "Workflow tool-call limit reached"
                    break

                calls_used += 1
                step.attempts += 1
                try:
                    result = tool(dict(step.arguments))
                    step.result = _json_value(result, "Tool result")
                    step.status = StepStatus.COMPLETED
                    step.error = None
                    succeeded = True
                    break
                except WorkflowValidationError as exc:
                    step.error = type(exc).__name__
                    step.status = StepStatus.FAILED
                    break
                except Exception as exc:
                    step.error = type(exc).__name__
                    if attempt < self.max_retries and isinstance(exc, self.retryable_exceptions):
                        if retry_delay > 0:
                            self.sleeper(retry_delay)
                        retry_delay = min(
                            self.retry_max_delay_seconds,
                            retry_delay * self.retry_backoff_multiplier,
                        )
                        continue
                    step.status = StepStatus.FAILED
                    break

            state.updated_at = _now()
            if not succeeded:
                state.status = WorkflowStatus.FAILED
                self.store.save(state)
                return state

            self.store.save(state)

        state.status = WorkflowStatus.COMPLETED
        state.updated_at = _now()
        self.store.save(state)
        return state
