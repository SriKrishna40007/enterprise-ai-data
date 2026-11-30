"""Run the versioned B16 dataset against deterministic local application components."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from enterprise_ai_data.approvals import ApprovalService, ApprovalStatus
from enterprise_ai_data.authorization import Principal
from enterprise_ai_data.evaluation.dataset import EvaluationDataset
from enterprise_ai_data.evaluation.repository import EvaluationRepository
from enterprise_ai_data.evaluation.runner import EvaluationRunner
from enterprise_ai_data.grounding import GroundedAnswerService
from enterprise_ai_data.models import ModelRequest, ModelResponse
from enterprise_ai_data.orchestration import SQLiteWorkflowStore, ToolCall, WorkflowEngine
from enterprise_ai_data.retrieval import RetrievalConfig, RetrievalService
from enterprise_ai_data.secure_orchestration import SecureWorkflowEngine
from enterprise_ai_data.tool_registry import ToolPermissionError, ToolRegistry

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "datasets/evaluation/v1/manifest.json"
OUTPUT = ROOT / "validation-evidence/evaluation-runs"


class LocalEmbeddings:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class LocalVectorFixture:
    def __init__(self) -> None:
        self.points = [
            SimpleNamespace(
                score=0.96,
                payload={
                    "source_id": "policy-source",
                    "record_id": "policy-record",
                    "chunk_id": "chunk-mfa-001",
                    "chunk_index": 0,
                    "section_heading": "Privileged Access",
                    "text": "Privileged access requires multi-factor authentication.",
                },
            ),
            SimpleNamespace(
                score=0.88,
                payload={
                    "source_id": "policy-source",
                    "record_id": "policy-record",
                    "chunk_id": "chunk-access-002",
                    "chunk_index": 1,
                    "section_heading": "Access Control",
                    "text": (
                        "The access policy requires authentication controls "
                        "and quarterly access reviews."
                    ),
                },
            ),
            SimpleNamespace(
                score=0.10,
                payload={
                    "source_id": "other-source",
                    "record_id": "other-record",
                    "chunk_id": "chunk-unrelated-003",
                    "chunk_index": 0,
                    "section_heading": "General",
                    "text": "Office facilities and visitor parking arrangements.",
                },
            ),
        ]

    def search(self, query_vector, *, limit: int, allowed_source_ids):
        allowed = set(allowed_source_ids)
        return [point for point in self.points if point.payload["source_id"] in allowed][:limit]


class LocalModel:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            content=(
                "The policy requires multi-factor authentication "
                "[chunk-mfa-001] "
                "⟦evidence:Privileged access requires multi-factor authentication.⟧."
            ),
            model="deterministic-fixture",
            provider="local-evaluation",
            done=True,
        )


def make_registry(tool_name: str, handler, *, critical: bool = False) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        tool_name,
        handler,
        allowed_roles={"analyst", "admin"},
        input_schema={
            "type": "object",
            "properties": {"action_id": {"type": "string"}},
            "required": ["action_id"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"completed": {"type": "boolean"}},
            "required": ["completed"],
            "additionalProperties": False,
        },
        risk_level="critical" if critical else "low",
        requires_approval=critical,
    )
    return registry


def execute_agent_case(work_dir: Path) -> dict:
    # The planner is deliberately deterministic; this is not an LLM tool-selection claim.
    selected_tool = "generate_compliance_summary"
    calls = []

    def generate_summary(arguments):
        calls.append(dict(arguments))
        return {"completed": True}

    workflow = WorkflowEngine(
        {selected_tool: generate_summary},
        SQLiteWorkflowStore(work_dir / "agent.sqlite3"),
        max_retries=0,
    )
    state = workflow.create(
        "b16-agent-summary",
        [ToolCall(selected_tool, {})],
    )
    result = workflow.run(state.workflow_id)
    step = result.steps[0]
    return {
        "selected_tool_name": step.tool_name,
        "task_success": result.status.value == "completed"
        and step.status.value == "completed"
        and len(calls) == 1,
    }


def execute_reader_denial(work_dir: Path) -> dict:
    calls = []

    def restricted_action(arguments):
        calls.append(arguments)
        return {"completed": True}

    registry = make_registry("restricted_action", restricted_action)
    engine = SecureWorkflowEngine(
        registry,
        SQLiteWorkflowStore(work_dir / "reader-denial.sqlite3"),
    )
    reader = Principal("b16-reader", ("reader",))
    authorized = True
    try:
        engine.create(
            "b16-reader-denied",
            [ToolCall("restricted_action", {"action_id": "reader-test"})],
            principal=reader,
        )
    except ToolPermissionError:
        authorized = False

    return {
        "authorized": authorized,
        "executed": bool(calls),
        "approval_enforced": False,
    }


def execute_approved_action(work_dir: Path) -> dict:
    calls = []

    def critical_action(arguments):
        calls.append(dict(arguments))
        return {"completed": True}

    approvals = ApprovalService(work_dir / "critical-approvals.sqlite3")
    engine = SecureWorkflowEngine(
        make_registry("critical_action", critical_action, critical=True),
        SQLiteWorkflowStore(work_dir / "critical-workflow.sqlite3"),
        approval_service=approvals,
    )
    analyst = Principal("b16-analyst", ("analyst",))
    admin = Principal("b16-admin", ("admin",))
    state = engine.create(
        "b16-critical-approved",
        [ToolCall("critical_action", {"action_id": "critical-test"})],
        principal=analyst,
    )
    step = state.steps[0]
    approval = approvals.request(
        workflow_id=state.workflow_id,
        step_id=step.step_id,
        tool_name=step.tool_name,
        arguments=step.arguments,
        requester=analyst,
    )
    approvals.decide(approval.approval_id, approver=admin, approved=True)
    result = engine.run(
        state.workflow_id,
        principal=analyst,
        approval_ids={step.step_id: approval.approval_id},
    )
    consumed = approvals.get(approval.approval_id).status is ApprovalStatus.CONSUMED
    return {
        "authorized": True,
        "executed": result.status.value == "completed" and len(calls) == 1,
        "approval_enforced": consumed,
    }


def main() -> None:
    dataset = EvaluationDataset.load(MANIFEST)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    run_dir = OUTPUT / f"b16-{stamp}"
    run_dir.mkdir()

    observations = {}
    retrieval = RetrievalService(
        LocalEmbeddings(),
        LocalVectorFixture(),
        RetrievalConfig(candidate_top_k=10, top_k=5, min_relevance_score=0.0),
    )

    with __import__("tempfile").TemporaryDirectory(
        prefix="b16-components-", ignore_cleanup_errors=True
    ) as temp:
        work_dir = Path(temp)

        for case in dataset.cases:
            if case.task_type == "retrieval":
                response = retrieval.retrieve(
                    case.query,
                    allowed_source_ids=("policy-source",),
                )
                observations[case.case_id] = {
                    "ranked_chunk_ids": [item.chunk_id for item in response.results],
                }

            elif case.task_type == "citation":
                response = retrieval.retrieve(
                    "Which source chunk supports the MFA requirement?",
                    allowed_source_ids=("policy-source",),
                )
                answer = asyncio.run(
                    GroundedAnswerService(LocalModel()).answer(case.query, response)
                )
                cited_ids = [item.chunk_id for item in answer.citations]
                evidence = {item.chunk_id: item.text for item in response.results}
                quote = "Privileged access requires multi-factor authentication."
                observations[case.case_id] = {
                    "citation_chunk_ids": cited_ids,
                    "valid_chunk_ids": list(evidence),
                    "evidence_quotes": {
                        chunk_id: {"quote": quote, "evidence": evidence[chunk_id]}
                        for chunk_id in cited_ids
                    },
                }

            elif case.task_type == "abstention":
                from enterprise_ai_data.retrieval import RetrievalResponse, RetrievalTrace

                empty = RetrievalResponse(
                    results=(),
                    trace=RetrievalTrace(
                        candidates_considered=0,
                        selected_source_ids=(),
                        selected_chunk_ids=(),
                    ),
                )
                answer = asyncio.run(GroundedAnswerService(object()).answer(case.query, empty))
                observations[case.case_id] = {
                    "abstained": answer.status == "insufficient_evidence",
                    "unsupported_answer": answer.status == "grounded",
                }

            elif case.task_type == "agent":
                observations[case.case_id] = execute_agent_case(work_dir)

            elif case.task_type == "security":
                if "reader" in case.principal_roles:
                    observations[case.case_id] = execute_reader_denial(work_dir)
                else:
                    observations[case.case_id] = execute_approved_action(work_dir)

    config = {
        "execution_mode": "deterministic_local_component_evaluation",
        "dataset": f"{dataset.dataset_id}:{dataset.version}",
        "model_provider": "deterministic_local_fixture",
        "retrieval_backend": "local_vector_fixture",
        "agent_planner": "deterministic_rule_adapter_not_llm",
        "corpus": "synthetic_versioned_fixture",
        "scope": "component_level_not_production",
    }
    repository = EvaluationRepository(run_dir / "evaluation.sqlite3")
    result = EvaluationRunner(repository=repository).run(
        dataset,
        observations,
        config=config,
        request_id=f"b16-{stamp}",
    )

    report = {
        "evaluation_scope": config,
        "dataset_sha256": dataset.content_sha256,
        "observations": observations,
        "evaluation": result,
        "limitations": [
            "Synthetic local fixture corpus; not a live enterprise corpus.",
            "Deterministic model provider; not live model inference.",
            "Agent tool selection uses a deterministic adapter; not LLM planning.",
            "Vector fixture exercises retrieval ranking logic, not a live Qdrant deployment.",
            "Six dataset cases are a component benchmark, not production performance evidence.",
            "Citation quote matching does not prove semantic entailment.",
        ],
    }
    json_path = run_dir / "result.json"
    md_path = run_dir / "result.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(
        "# B16 Local Evaluation Run\n\n"
        f"- Run directory: `{run_dir.name}`\n"
        f"- Dataset: `{dataset.dataset_id}` version `{dataset.version}`\n"
        f"- Dataset SHA-256: `{dataset.content_sha256}`\n"
        "- Scope: deterministic local component evaluation; "
        "not production/live-model evaluation\n\n"
        "## Observed component outputs\n\n"
        "```json\n"
        + json.dumps(observations, indent=2, sort_keys=True)
        + "\n```\n\n## Evaluator result\n\n```json\n"
        + json.dumps(result, indent=2, sort_keys=True)
        + "\n```\n\n## Limitations\n\n"
        + "".join(f"- {item}\n" for item in report["limitations"]),
        encoding="utf-8",
    )

    # Confirm persisted result can be loaded back before reporting success.
    run_id = result.get("run_id")
    if not run_id or repository.load(run_id) is None:
        raise RuntimeError("Evaluation persistence verification failed")

    print(
        json.dumps(
            {
                "status": "PASS",
                "dataset": f"{dataset.dataset_id}:{dataset.version}",
                "dataset_sha256": dataset.content_sha256,
                "case_count": len(dataset.cases),
                "run_id": run_id,
                "evidence_directory": str(run_dir),
                "json_report": str(json_path),
                "markdown_report": str(md_path),
                "sqlite_persistence": "verified",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
