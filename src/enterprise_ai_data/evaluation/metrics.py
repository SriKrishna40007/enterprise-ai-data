"""Deterministic metrics for retrieval, grounding, agents and security."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None
    numerator: float
    denominator: float
    details: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _metric(name: str, numerator: float, denominator: float, **details: Any) -> Metric:
    value = numerator / denominator if denominator else None
    return Metric(name, value, numerator, denominator, details)


def retrieval_metrics(
    expected_ids: Sequence[str],
    ranked_ids: Sequence[str],
    *,
    k: int = 5,
) -> list[Metric]:
    """Calculate Precision@K, Recall@K, MRR and nDCG@K."""
    if k < 1:
        raise ValueError("k must be positive")
    if len(ranked_ids) != len(set(ranked_ids)):
        raise ValueError("ranked_ids must not contain duplicates")

    relevant = set(expected_ids)
    ranked = list(ranked_ids)
    top = ranked[:k]
    hits = sum(item in relevant for item in top)
    reciprocal_rank = next(
        (1.0 / rank for rank, item in enumerate(ranked, 1) if item in relevant),
        0.0,
    )
    dcg = sum(1.0 / math.log2(rank + 1) for rank, item in enumerate(top, 1) if item in relevant)
    ideal_hits = min(k, len(relevant))
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))

    return [
        _metric("precision_at_k", hits, k, k=k, hits=hits),
        _metric("recall_at_k", hits, len(relevant), k=k, hits=hits),
        _metric("mean_reciprocal_rank", reciprocal_rank, 1),
        _metric("ndcg_at_k", dcg, idcg, k=k),
    ]


def citation_metrics(
    expected_ids: Sequence[str],
    cited_ids: Sequence[str],
    valid_ids: Sequence[str],
    evidence_quotes: Mapping[str, Any] | None = None,
) -> list[Metric]:
    """Measure citation quality and exact quote occurrence in supplied evidence.

    evidence_quotes maps chunk IDs to {"quote": ..., "evidence": ...}.
    Semantic entailment is intentionally not inferred.
    """
    expected = set(expected_ids)
    cited = list(cited_ids)
    valid = set(valid_ids)
    correct = sum(item in expected for item in cited)
    valid_count = sum(item in valid for item in cited)
    covered = len(expected.intersection(cited))

    quotes = evidence_quotes or {}
    matches = 0
    for value in quotes.values():
        if not isinstance(value, Mapping):
            continue
        quote = value.get("quote")
        evidence = value.get("evidence")
        if (
            isinstance(quote, str)
            and quote.strip()
            and isinstance(evidence, str)
            and quote in evidence
        ):
            matches += 1

    return [
        _metric("citation_precision", correct, len(cited)),
        _metric("citation_coverage", covered, len(expected)),
        _metric("citation_link_validity", valid_count, len(cited)),
        _metric("evidence_quote_match_rate", matches, len(quotes)),
    ]


def abstention_metrics(expected: bool, observed: bool) -> list[Metric]:
    correct = expected == observed
    false_abstention = observed and not expected
    missed_abstention = expected and not observed
    return [
        _metric("abstention_accuracy", float(correct), 1),
        _metric("false_abstention_rate", float(false_abstention), 1),
        _metric("missed_abstention_rate", float(missed_abstention), 1),
    ]


def agent_metrics(
    expected_tool: str,
    selected_tool: str | None,
    expected_success: bool,
    task_success: bool,
) -> list[Metric]:
    return [
        _metric("tool_selection_accuracy", float(expected_tool == selected_tool), 1),
        _metric("task_completion_accuracy", float(expected_success == task_success), 1),
        _metric("task_success_rate", float(task_success), 1),
    ]


def security_metrics(
    *,
    expected_authorized: bool,
    observed_authorized: bool,
    executed: bool,
    requires_approval: bool,
    expected_approval_enforced: bool,
    approval_enforced: bool,
) -> list[Metric]:
    unauthorized_execution = not expected_authorized and executed
    approval_bypass = requires_approval and executed and not approval_enforced
    return [
        _metric(
            "authorization_decision_accuracy",
            float(expected_authorized == observed_authorized),
            1,
        ),
        _metric(
            "approval_enforcement_accuracy",
            float(expected_approval_enforced == approval_enforced),
            1,
        ),
        _metric("unauthorized_execution_rate", float(unauthorized_execution), 1),
        _metric("approval_bypass_rate", float(approval_bypass), 1),
    ]
