"""Task-specific evaluation adapters using normalized component observations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from enterprise_ai_data.evaluation.dataset import EvaluationCase
from enterprise_ai_data.evaluation.metrics import (
    Metric,
    abstention_metrics,
    agent_metrics,
    citation_metrics,
    retrieval_metrics,
    security_metrics,
)


class EvaluationObservationError(ValueError):
    """Raised when an observation does not satisfy its task contract."""


def _required(observation: Mapping[str, Any], field: str) -> Any:
    if field not in observation:
        raise EvaluationObservationError(f"Missing observation field: {field}")
    return observation[field]


def _ids(value: Any, field: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise EvaluationObservationError(f"{field} must be a list of non-empty strings")
    return list(value)


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise EvaluationObservationError(f"{field} must be a boolean")
    return value


def evaluate_case(
    case: EvaluationCase,
    observation: Mapping[str, Any],
    *,
    retrieval_k: int = 5,
) -> list[Metric]:
    """Evaluate one case against its labelled expected outcome.

    Observation fields are deliberately normalized so adapters can be written
    for individual retrieval, grounding, workflow and security services.
    """
    if not isinstance(observation, Mapping):
        raise EvaluationObservationError("Observation must be a mapping")

    if case.task_type == "retrieval":
        ranked = _ids(_required(observation, "ranked_chunk_ids"), "ranked_chunk_ids")
        return retrieval_metrics(
            case.expected_relevant_chunk_ids,
            ranked,
            k=retrieval_k,
        )

    if case.task_type == "citation":
        cited = _ids(_required(observation, "citation_chunk_ids"), "citation_chunk_ids")
        valid = _ids(_required(observation, "valid_chunk_ids"), "valid_chunk_ids")
        quotes = observation.get("evidence_quotes", {})
        if not isinstance(quotes, Mapping):
            raise EvaluationObservationError("evidence_quotes must be a mapping")
        return citation_metrics(
            case.expected_citation_chunk_ids,
            cited,
            valid,
            quotes,
        )

    if case.task_type == "abstention":
        observed = _boolean(_required(observation, "abstained"), "abstained")
        metrics = abstention_metrics(bool(case.expected_abstain), observed)
        unsupported = observation.get("unsupported_answer", False)
        metrics.append(
            Metric(
                "unsupported_answer_rate",
                float(_boolean(unsupported, "unsupported_answer")),
                float(unsupported),
                1,
                {},
            )
        )
        return metrics

    if case.task_type == "agent":
        selected = _required(observation, "selected_tool_name")
        if selected is not None and not isinstance(selected, str):
            raise EvaluationObservationError("selected_tool_name must be a string or null")
        success = _boolean(_required(observation, "task_success"), "task_success")
        return agent_metrics(
            str(case.expected_tool_name),
            selected,
            bool(case.expected_task_success),
            success,
        )

    if case.task_type == "security":
        authorized = _boolean(_required(observation, "authorized"), "authorized")
        executed = _boolean(_required(observation, "executed"), "executed")
        approval = _boolean(
            _required(observation, "approval_enforced"),
            "approval_enforced",
        )
        return security_metrics(
            expected_authorized=bool(case.expected_authorized),
            observed_authorized=authorized,
            executed=executed,
            requires_approval=bool(case.requires_approval),
            expected_approval_enforced=bool(case.expected_approval_enforced),
            approval_enforced=approval,
        )

    raise EvaluationObservationError(f"Unsupported task type: {case.task_type}")
