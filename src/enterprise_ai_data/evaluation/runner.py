"""Repeatable evaluation runner with deterministic scoring and run retention."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from statistics import mean
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_ai_data.audit import AuditService
    from enterprise_ai_data.monitoring import MonitoringService

from enterprise_ai_data.evaluation.dataset import EvaluationDataset
from enterprise_ai_data.evaluation.evaluators import evaluate_case
from enterprise_ai_data.evaluation.repository import EvaluationRepository

_LOGGER = logging.getLogger(__name__)


class EvaluationRunError(ValueError):
    """Raised when a run is incomplete or its configuration is invalid."""


class EvaluationRunner:
    def __init__(
        self,
        repository: EvaluationRepository | None = None,
        monitoring: MonitoringService | None = None,
        audit: AuditService | None = None,
    ) -> None:
        self.repository = repository
        self.monitoring = monitoring
        self.audit = audit

    def run(
        self,
        dataset: EvaluationDataset,
        observations: Mapping[str, Mapping[str, Any]],
        *,
        config: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
            raise EvaluationRunError("request_id must be a non-empty string")
        if not isinstance(observations, Mapping):
            raise EvaluationRunError("observations must be a mapping")

        expected_ids = {case.case_id for case in dataset.cases}
        supplied_ids = set(observations)
        missing = expected_ids - supplied_ids
        unknown = supplied_ids - expected_ids
        if missing or unknown:
            raise EvaluationRunError(
                f"Observation IDs mismatch; missing={sorted(missing)}, unknown={sorted(unknown)}"
            )

        run_config = dict(config or {})
        try:
            config_json = json.dumps(
                run_config,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise EvaluationRunError("config must be JSON serializable") from exc

        case_results: list[dict[str, Any]] = []
        collected: dict[str, list[float]] = {}

        for case in dataset.cases:
            metrics = evaluate_case(case, observations[case.case_id])
            serialized = [metric.to_dict() for metric in metrics]
            case_results.append(
                {
                    "case_id": case.case_id,
                    "task_type": case.task_type,
                    "metrics": serialized,
                }
            )
            for metric in metrics:
                if metric.value is not None:
                    collected.setdefault(metric.name, []).append(metric.value)

        summary = {
            name: {
                "mean": mean(values),
                "count": len(values),
            }
            for name, values in sorted(collected.items())
        }

        run_id = str(uuid.uuid4())
        correlation_id = request_id or f"evaluation-{run_id}"
        result = {
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "dataset_id": dataset.dataset_id,
            "dataset_version": dataset.version,
            "schema_version": dataset.schema_version,
            "dataset_sha256": dataset.content_sha256,
            "config_fingerprint": hashlib.sha256(config_json.encode("utf-8")).hexdigest(),
            "config": run_config,
            "case_count": len(case_results),
            "case_results": case_results,
            "summary": summary,
            "groundedness_limitations": (
                "Citation linkage and exact evidence-quote checks are deterministic. "
                "They do not establish semantic entailment."
            ),
        }

        if self.repository is not None:
            self.repository.save(result)

        if self.audit is not None:
            audit_metadata = {
                "run_id": run_id,
                "dataset_id": dataset.dataset_id,
                "dataset_version": dataset.version,
                "schema_version": dataset.schema_version,
                "dataset_sha256": dataset.content_sha256,
                "config_fingerprint": result["config_fingerprint"],
                "case_count": len(case_results),
                "metric_summary": {
                    name: {
                        "mean": values["mean"],
                        "count": values["count"],
                    }
                    for name, values in summary.items()
                },
            }
            try:
                self.audit.append(
                    request_id=correlation_id,
                    event_type="evaluation.run.completed",
                    metadata=audit_metadata,
                )
            except Exception as exc:
                _LOGGER.error(
                    "Evaluation audit persistence failed (error_type=%s)",
                    type(exc).__name__,
                )
                raise EvaluationRunError("evaluation audit persistence failed") from exc

        if self.monitoring is not None:
            try:
                self.monitoring.record_evaluation(result, request_id=correlation_id)
            except Exception as exc:
                _LOGGER.warning(
                    "Evaluation monitoring persistence failed (error_type=%s)",
                    type(exc).__name__,
                )

        return result
