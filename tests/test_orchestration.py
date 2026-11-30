import pytest

from enterprise_ai_data.orchestration import (
    SQLiteWorkflowStore,
    StepStatus,
    ToolCall,
    WorkflowEngine,
    WorkflowStateError,
    WorkflowStatus,
    WorkflowValidationError,
)


def make_engine(tmp_path, tools, **limits):
    store = SQLiteWorkflowStore(tmp_path / "workflows.sqlite3")
    return WorkflowEngine(tools, store, **limits), store


def test_deterministic_multistep_workflow(tmp_path):
    events = []

    def add(arguments):
        events.append("add")
        return {"value": arguments["left"] + arguments["right"]}

    def double(arguments):
        events.append("double")
        return {"value": arguments["value"] * 2}

    engine, store = make_engine(
        tmp_path,
        {"add": add, "double": double},
    )
    state = engine.create(
        "workflow-1",
        [
            ToolCall("add", {"left": 2, "right": 3}),
            ToolCall("double", {"value": 5}),
        ],
    )

    assert state.status is WorkflowStatus.PENDING
    result = engine.run("workflow-1")

    assert result.status is WorkflowStatus.COMPLETED
    assert events == ["add", "double"]
    assert [step.result for step in result.steps] == [
        {"value": 5},
        {"value": 10},
    ]
    assert all(step.status is StepStatus.COMPLETED for step in result.steps)
    assert store.load("workflow-1").status is WorkflowStatus.COMPLETED


def test_completed_steps_are_not_reexecuted(tmp_path):
    calls = []
    engine, _ = make_engine(
        tmp_path,
        {"record": lambda arguments: calls.append(arguments["value"]) or "ok"},
    )
    engine.create("workflow-2", [ToolCall("record", {"value": "once"})])

    engine.run("workflow-2")

    assert calls == ["once"]


def test_unregistered_tool_is_rejected_before_persistence(tmp_path):
    engine, _ = make_engine(tmp_path, {"safe": lambda arguments: "ok"})

    with pytest.raises(WorkflowValidationError, match="not registered"):
        engine.create("workflow-invalid", [ToolCall("unknown")])

    with pytest.raises(WorkflowStateError, match="does not exist"):
        engine.store.load("workflow-invalid")


def test_workflow_step_limit_is_enforced(tmp_path):
    engine, _ = make_engine(
        tmp_path,
        {"safe": lambda arguments: "ok"},
        max_steps=1,
    )

    with pytest.raises(WorkflowValidationError, match="step limit"):
        engine.create(
            "workflow-limit",
            [ToolCall("safe"), ToolCall("safe")],
        )


def test_tool_failure_retries_then_completes(tmp_path):
    attempts = []

    def flaky(arguments):
        attempts.append(1)
        if len(attempts) == 1:
            raise TimeoutError("temporary failure")
        return {"ok": True}

    engine, _ = make_engine(
        tmp_path,
        {"flaky": flaky},
        max_retries=1,
    )
    engine.create("workflow-retry", [ToolCall("flaky")])

    result = engine.run("workflow-retry")

    assert result.status is WorkflowStatus.COMPLETED
    assert attempts == [1, 1]
    assert result.steps[0].attempts == 2
    assert result.steps[0].result == {"ok": True}


def test_tool_failure_after_retries_marks_workflow_failed(tmp_path):
    calls = []
    engine, store = make_engine(
        tmp_path,
        {
            "broken": lambda arguments: (
                calls.append(1) or (_ for _ in ()).throw(TimeoutError("failure"))
            )
        },
        max_retries=2,
    )
    engine.create("workflow-failed", [ToolCall("broken")])

    result = engine.run("workflow-failed")

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.FAILED
    assert result.steps[0].attempts == 3
    assert len(calls) == 3
    assert store.load("workflow-failed").status is WorkflowStatus.FAILED


def test_non_json_tool_result_fails_without_retry(tmp_path):
    calls = []

    def unsafe_result(arguments):
        calls.append(1)
        return object()

    engine, _ = make_engine(
        tmp_path,
        {"unsafe-result": unsafe_result},
        max_retries=3,
    )
    engine.create("workflow-result", [ToolCall("unsafe-result")])

    result = engine.run("workflow-result")

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.FAILED
    assert result.steps[0].error == "WorkflowValidationError"
    assert len(calls) == 1


def test_workflow_state_survives_store_recreation(tmp_path):
    database = tmp_path / "workflows.sqlite3"
    engine = WorkflowEngine(
        {"safe": lambda arguments: {"saved": arguments["value"]}},
        SQLiteWorkflowStore(database),
    )
    engine.create("workflow-persist", [ToolCall("safe", {"value": 42})])
    engine.run("workflow-persist")

    recovered = SQLiteWorkflowStore(database).load("workflow-persist")

    assert recovered.status is WorkflowStatus.COMPLETED
    assert recovered.steps[0].result == {"saved": 42}


def test_interrupted_step_is_not_replayed_automatically(tmp_path):
    engine, store = make_engine(
        tmp_path,
        {"safe": lambda arguments: {"ok": True}},
    )
    state = engine.create("workflow-interrupted", [ToolCall("safe")])
    state.status = WorkflowStatus.RUNNING
    state.steps[0].status = StepStatus.RUNNING
    store.save(state)

    recovered = store.load("workflow-interrupted")

    assert recovered.status is WorkflowStatus.INTERRUPTED
    assert recovered.steps[0].status is StepStatus.INTERRUPTED

    with pytest.raises(WorkflowStateError, match="explicit replay"):
        engine.run("workflow-interrupted")


def test_interrupted_step_requires_explicit_replay(tmp_path):
    calls = []
    engine, store = make_engine(
        tmp_path,
        {"safe": lambda arguments: calls.append(1) or {"ok": True}},
    )
    state = engine.create("workflow-replay", [ToolCall("safe")])
    state.status = WorkflowStatus.INTERRUPTED
    state.steps[0].status = StepStatus.INTERRUPTED
    store.save(state)

    result = engine.run("workflow-replay", retry_interrupted=True)

    assert result.status is WorkflowStatus.COMPLETED
    assert calls == [1]


def test_tool_call_limit_is_enforced(tmp_path):
    calls = []
    engine, _ = make_engine(
        tmp_path,
        {"safe": lambda arguments: calls.append(1) or "ok"},
        max_tool_calls=1,
    )
    engine.create(
        "workflow-call-limit",
        [ToolCall("safe"), ToolCall("safe")],
    )

    result = engine.run("workflow-call-limit")

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].status is StepStatus.COMPLETED
    assert result.steps[1].status is StepStatus.FAILED
    assert len(calls) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"value": object()},
        {"value": float("nan")},
    ],
)
def test_non_json_arguments_are_rejected(tmp_path, arguments):
    engine, _ = make_engine(
        tmp_path,
        {"safe": lambda values: "ok"},
    )

    with pytest.raises(WorkflowValidationError, match="JSON-compatible"):
        engine.create("workflow-invalid-args", [ToolCall("safe", arguments)])


def test_duplicate_workflow_id_is_rejected_without_overwrite(tmp_path):
    engine, store = make_engine(
        tmp_path,
        {"safe": lambda arguments: "ok"},
    )
    engine.create("workflow-duplicate", [ToolCall("safe", {"original": True})])

    with pytest.raises(WorkflowStateError, match="already exists"):
        engine.create("workflow-duplicate", [ToolCall("safe", {"new": True})])

    recovered = store.load("workflow-duplicate")
    assert recovered.steps[0].arguments == {"original": True}


def test_retry_uses_bounded_exponential_backoff(tmp_path):
    calls = []
    delays = []

    def flaky(arguments):
        calls.append(1)
        if len(calls) < 4:
            raise TimeoutError("temporary failure")
        return {"ok": True}

    engine, store = make_engine(
        tmp_path,
        {"flaky": flaky},
        max_retries=3,
        retry_initial_delay_seconds=0.1,
        retry_backoff_multiplier=2,
        retry_max_delay_seconds=0.25,
        sleeper=delays.append,
    )
    engine.create("workflow-backoff", [ToolCall("flaky")])

    result = engine.run("workflow-backoff")

    assert result.status is WorkflowStatus.COMPLETED
    assert result.steps[0].attempts == 4
    assert calls == [1, 1, 1, 1]
    assert delays == pytest.approx([0.1, 0.2, 0.25])
    assert store.load("workflow-backoff").status is WorkflowStatus.COMPLETED


def test_non_retryable_error_does_not_sleep_or_retry(tmp_path):
    calls = []
    delays = []

    def permanent_failure(arguments):
        calls.append(1)
        raise PermissionError("not retryable")

    engine, _ = make_engine(
        tmp_path,
        {"permanent": permanent_failure},
        max_retries=4,
        sleeper=delays.append,
    )
    engine.create("workflow-permanent", [ToolCall("permanent")])

    result = engine.run("workflow-permanent")

    assert result.status is WorkflowStatus.FAILED
    assert result.steps[0].attempts == 1
    assert calls == [1]
    assert delays == []


@pytest.mark.parametrize(
    "configuration",
    [
        {"retry_initial_delay_seconds": -0.1},
        {"retry_initial_delay_seconds": float("nan")},
        {"retry_initial_delay_seconds": float("inf")},
        {"retry_backoff_multiplier": 0.5},
        {"retry_backoff_multiplier": float("nan")},
        {"retry_max_delay_seconds": -1},
        {"retry_max_delay_seconds": float("inf")},
        {"sleeper": None},
    ],
)
def test_invalid_retry_configuration_is_rejected(tmp_path, configuration):
    with pytest.raises(ValueError):
        make_engine(
            tmp_path,
            {"safe": lambda arguments: "ok"},
            **configuration,
        )
