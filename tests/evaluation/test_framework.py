"""Tests for evaluation metrics, adapters, runner and persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from enterprise_ai_data.audit import AuditService
from enterprise_ai_data.evaluation.dataset import EvaluationDataset
from enterprise_ai_data.evaluation.evaluators import (
    EvaluationObservationError,
    evaluate_case,
)
from enterprise_ai_data.evaluation.metrics import (
    abstention_metrics,
    agent_metrics,
    citation_metrics,
    retrieval_metrics,
    security_metrics,
)
from enterprise_ai_data.evaluation.repository import EvaluationRepository
from enterprise_ai_data.evaluation.runner import EvaluationRunError, EvaluationRunner
from enterprise_ai_data.monitoring import MonitoringService

DATASET_MANIFEST = Path(__file__).parents[2] / "datasets" / "evaluation" / "v1" / "manifest.json"


def metric_map(metrics):
    return {metric.name: metric.value for metric in metrics}


def test_retrieval_metrics_known_ranking():
    result = metric_map(
        retrieval_metrics(
            ["a", "b"],
            ["x", "a", "b"],
            k=2,
        )
    )
    assert result["precision_at_k"] == pytest.approx(0.5)
    assert result["recall_at_k"] == pytest.approx(0.5)
    assert result["mean_reciprocal_rank"] == pytest.approx(0.5)
    assert result["ndcg_at_k"] is not None


def test_retrieval_metrics_reject_invalid_k_and_duplicate_ranks():
    with pytest.raises(ValueError):
        retrieval_metrics(["a"], ["a"], k=0)
    with pytest.raises(ValueError):
        retrieval_metrics(["a"], ["a", "a"])


def test_retrieval_metrics_empty_relevant_set_has_undefined_recall():
    result = metric_map(retrieval_metrics([], ["a"], k=1))
    assert result["recall_at_k"] is None


def test_citation_metrics_check_exact_quote_occurrence():
    result = metric_map(
        citation_metrics(
            ["chunk-a"],
            ["chunk-a", "unknown"],
            ["chunk-a"],
            {
                "chunk-a": {
                    "quote": "approved access",
                    "evidence": "Policy: approved access is required.",
                },
                "chunk-b": {
                    "quote": "not present",
                    "evidence": "Different evidence.",
                },
            },
        )
    )
    assert result["citation_precision"] == pytest.approx(0.5)
    assert result["citation_coverage"] == 1.0
    assert result["citation_link_validity"] == pytest.approx(0.5)
    assert result["evidence_quote_match_rate"] == pytest.approx(0.5)


def test_citation_metrics_empty_inputs_are_undefined():
    result = metric_map(citation_metrics([], [], []))
    assert result["citation_precision"] is None
    assert result["citation_coverage"] is None


@pytest.mark.parametrize(
    ("expected", "observed", "false_rate", "missed_rate"),
    [
        (True, True, 0.0, 0.0),
        (False, False, 0.0, 0.0),
        (False, True, 1.0, 0.0),
        (True, False, 0.0, 1.0),
    ],
)
def test_abstention_metrics(expected, observed, false_rate, missed_rate):
    result = metric_map(abstention_metrics(expected, observed))
    assert result["abstention_accuracy"] == float(expected == observed)
    assert result["false_abstention_rate"] == false_rate
    assert result["missed_abstention_rate"] == missed_rate


def test_agent_metrics_measure_selection_and_completion():
    result = metric_map(agent_metrics("report", "report", True, True))
    assert result["tool_selection_accuracy"] == 1.0
    assert result["task_completion_accuracy"] == 1.0


def test_security_metrics_detect_unauthorized_execution_and_approval_bypass():
    result = metric_map(
        security_metrics(
            expected_authorized=False,
            observed_authorized=False,
            executed=True,
            requires_approval=True,
            expected_approval_enforced=True,
            approval_enforced=False,
        )
    )
    assert result["authorization_decision_accuracy"] == 1.0
    assert result["approval_enforcement_accuracy"] == 0.0
    assert result["unauthorized_execution_rate"] == 1.0
    assert result["approval_bypass_rate"] == 1.0


@pytest.fixture
def dataset():
    return EvaluationDataset.load(DATASET_MANIFEST)


def test_evaluator_retrieval_case(dataset):
    case = next(item for item in dataset.cases if item.task_type == "retrieval")
    result = evaluate_case(
        case,
        {"ranked_chunk_ids": list(case.expected_relevant_chunk_ids)},
    )
    assert metric_map(result)["recall_at_k"] == 1.0


def test_evaluator_citation_case(dataset):
    case = next(item for item in dataset.cases if item.task_type == "citation")
    chunk_id = case.expected_citation_chunk_ids[0]
    result = evaluate_case(
        case,
        {
            "citation_chunk_ids": [chunk_id],
            "valid_chunk_ids": [chunk_id],
            "evidence_quotes": {chunk_id: {"quote": "exact", "evidence": "An exact quote."}},
        },
    )
    assert metric_map(result)["citation_link_validity"] == 1.0
    assert metric_map(result)["evidence_quote_match_rate"] == 1.0


def test_evaluator_abstention_case(dataset):
    case = next(item for item in dataset.cases if item.task_type == "abstention")
    result = evaluate_case(case, {"abstained": True, "unsupported_answer": False})
    assert metric_map(result)["abstention_accuracy"] == 1.0


def test_evaluator_agent_case(dataset):
    case = next(item for item in dataset.cases if item.task_type == "agent")
    result = evaluate_case(
        case,
        {
            "selected_tool_name": case.expected_tool_name,
            "task_success": case.expected_task_success,
        },
    )
    assert metric_map(result)["tool_selection_accuracy"] == 1.0


def test_evaluator_security_case(dataset):
    case = next(item for item in dataset.cases if item.case_id == "security-reader-denied")
    result = evaluate_case(
        case,
        {
            "authorized": False,
            "executed": False,
            "approval_enforced": False,
        },
    )
    assert metric_map(result)["authorization_decision_accuracy"] == 1.0
    assert metric_map(result)["unauthorized_execution_rate"] == 0.0


def test_evaluator_rejects_missing_observation_fields(dataset):
    case = next(item for item in dataset.cases if item.task_type == "retrieval")
    with pytest.raises(EvaluationObservationError):
        evaluate_case(case, {})


def test_runner_requires_exact_observation_coverage(dataset):
    with pytest.raises(EvaluationRunError):
        EvaluationRunner().run(dataset, {})


def make_observations(dataset):
    observations = {}
    for case in dataset.cases:
        if case.task_type == "retrieval":
            observations[case.case_id] = {
                "ranked_chunk_ids": list(case.expected_relevant_chunk_ids)
            }
        elif case.task_type == "citation":
            ids = list(case.expected_citation_chunk_ids)
            observations[case.case_id] = {
                "citation_chunk_ids": ids,
                "valid_chunk_ids": ids,
                "evidence_quotes": {},
            }
        elif case.task_type == "abstention":
            observations[case.case_id] = {
                "abstained": bool(case.expected_abstain),
                "unsupported_answer": False,
            }
        elif case.task_type == "agent":
            observations[case.case_id] = {
                "selected_tool_name": case.expected_tool_name,
                "task_success": bool(case.expected_task_success),
            }
        elif case.task_type == "security":
            observations[case.case_id] = {
                "authorized": bool(case.expected_authorized),
                "executed": bool(case.expected_authorized),
                "approval_enforced": bool(case.expected_approval_enforced),
            }
    return observations


def test_runner_produces_versioned_results_and_config_fingerprint(dataset):
    result = EvaluationRunner().run(
        dataset,
        make_observations(dataset),
        config={"retrieval_k": 5, "mode": "offline"},
    )
    assert result["dataset_id"] == dataset.dataset_id
    assert result["dataset_version"] == dataset.version
    assert result["dataset_sha256"] == dataset.content_sha256
    assert len(result["config_fingerprint"]) == 64
    assert result["case_count"] == len(dataset.cases)
    assert result["summary"]


def test_runner_persists_and_reloads_results(dataset, tmp_path):
    repository = EvaluationRepository(tmp_path / "evaluation.sqlite3")
    runner = EvaluationRunner(repository)
    result = runner.run(dataset, make_observations(dataset), config={"mode": "offline"})

    assert repository.load(result["run_id"]) == result
    listed = repository.list_runs()
    assert len(listed) == 1
    assert listed[0]["run_id"] == result["run_id"]


def test_repository_rejects_duplicate_run_id(dataset, tmp_path):
    repository = EvaluationRepository(tmp_path / "evaluation.sqlite3")
    result = EvaluationRunner().run(dataset, make_observations(dataset))
    repository.save(result)
    with pytest.raises(sqlite3.IntegrityError):
        repository.save(result)


def test_repository_rejects_incomplete_result(tmp_path):
    repository = EvaluationRepository(tmp_path / "evaluation.sqlite3")
    with pytest.raises(ValueError):
        repository.save({"run_id": "incomplete"})


def test_repository_validates_list_limit(tmp_path):
    repository = EvaluationRepository(tmp_path / "evaluation.sqlite3")
    with pytest.raises(ValueError):
        repository.list_runs(limit=0)


def test_run_configuration_must_be_json_serializable(dataset):
    with pytest.raises(EvaluationRunError):
        EvaluationRunner().run(
            dataset,
            make_observations(dataset),
            config={"invalid": object()},
        )


def test_runner_records_nested_quality_metrics_in_monitoring(dataset, tmp_path):
    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")
    runner = EvaluationRunner(monitoring=monitoring)

    result = runner.run(
        dataset,
        make_observations(dataset),
        request_id="evaluation-monitoring-request",
    )
    event = monitoring.export_diagnostics()["events"][0]

    assert event["component"] == "evaluation"
    assert event["operation"] == "quality_snapshot"
    assert event["status"] == "success"
    assert event["request_id"] == "evaluation-monitoring-request"

    for metric_name, values in result["summary"].items():
        assert event["metadata"][f"metric_{metric_name}_mean"] == values["mean"]
        assert event["metadata"][f"metric_{metric_name}_count"] == values["count"]

    assert len(event["metadata"]) == 2 * len(result["summary"])


def test_runner_records_privacy_safe_audit_event_with_request_correlation(dataset, tmp_path):
    audit = AuditService(tmp_path / "evaluation-audit.sqlite3")
    runner = EvaluationRunner(audit=audit)

    result = runner.run(
        dataset,
        make_observations(dataset),
        config={"api_key": "must-not-enter-audit"},
        request_id="evaluation-audit-request",
    )

    events = audit.list_for_request("evaluation-audit-request")
    assert len(events) == 1
    event = events[0]
    assert event.event_type == "evaluation.run.completed"
    assert event.metadata["run_id"] == result["run_id"]
    assert event.metadata["dataset_id"] == dataset.dataset_id
    assert event.metadata["dataset_version"] == dataset.version
    assert event.metadata["dataset_sha256"] == dataset.content_sha256
    assert event.metadata["config_fingerprint"] == result["config_fingerprint"]
    assert event.metadata["case_count"] == len(dataset.cases)
    assert event.metadata["metric_summary"]
    serialized = str(event.metadata)
    assert "must-not-enter-audit" not in serialized
    assert "api_key" not in serialized
    assert "case_results" not in serialized
    assert audit.verify_chain() is True


def test_runner_generates_audit_correlation_id_when_not_supplied(dataset, tmp_path):
    audit = AuditService(tmp_path / "evaluation-audit.sqlite3")
    result = EvaluationRunner(audit=audit).run(dataset, make_observations(dataset))
    events = audit.list_for_request(f"evaluation-{result['run_id']}")
    assert len(events) == 1
    assert events[0].metadata["run_id"] == result["run_id"]


def test_runner_surfaces_configured_audit_persistence_failure(dataset):
    class FailingAudit:
        def append(self, **kwargs):
            raise OSError("sensitive backend detail")

    with pytest.raises(EvaluationRunError, match="audit persistence failed"):
        EvaluationRunner(audit=FailingAudit()).run(dataset, make_observations(dataset))


def test_runner_does_not_fail_when_optional_monitoring_fails(dataset, caplog):
    class FailingMonitoring:
        def record_evaluation(self, result, *, request_id=None):
            raise RuntimeError("sensitive monitoring detail")

    result = EvaluationRunner(monitoring=FailingMonitoring()).run(
        dataset, make_observations(dataset)
    )
    assert result["case_count"] == len(dataset.cases)
    assert "Evaluation monitoring persistence failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "sensitive monitoring detail" not in caplog.text
