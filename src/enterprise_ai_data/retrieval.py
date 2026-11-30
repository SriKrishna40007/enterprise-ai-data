"""Authorized semantic retrieval, local reranking and relevance tracing."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from enterprise_ai_data.embeddings import LocalEmbeddingService
from enterprise_ai_data.vector_store import QdrantVectorStore

_TOKEN_PATTERN = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True)
class RetrievalConfig:
    """Controls candidate retrieval, reranking and final result selection."""

    candidate_top_k: int = 20
    top_k: int = 5
    min_relevance_score: float = 0.25
    semantic_weight: float = 0.65
    lexical_weight: float = 0.35

    def __post_init__(self) -> None:
        if self.candidate_top_k <= 0 or self.top_k <= 0:
            raise ValueError("Retrieval top-k values must be positive.")
        if self.top_k > self.candidate_top_k:
            raise ValueError("Final top-k cannot exceed candidate top-k.")
        numeric_values = (
            self.min_relevance_score,
            self.semantic_weight,
            self.lexical_weight,
        )
        if not all(math.isfinite(value) for value in numeric_values):
            raise ValueError("Relevance threshold and reranking weights must be finite.")
        if not 0.0 <= self.min_relevance_score <= 1.0:
            raise ValueError("Minimum relevance score must be between 0 and 1.")
        if self.semantic_weight < 0 or self.lexical_weight < 0:
            raise ValueError("Reranking weights cannot be negative.")
        if self.semantic_weight + self.lexical_weight <= 0:
            raise ValueError("At least one reranking weight must be positive.")


@dataclass(frozen=True)
class RetrievedChunk:
    """A selected chunk with provenance and relevance scores."""

    source_id: str
    record_id: str
    chunk_id: str
    chunk_index: int
    text: str
    section_heading: str | None
    semantic_score: float
    lexical_score: float
    relevance_score: float
    content_sha256: str | None = None
    parser_version: str | None = None
    contract_version: str | None = None
    chunking_version: str | None = None


@dataclass(frozen=True)
class RetrievalTrace:
    """Audit information describing the retrieval and selection outcome."""

    candidates_considered: int
    selected_source_ids: tuple[str, ...]
    selected_chunk_ids: tuple[str, ...]


@dataclass(frozen=True)
class RetrievalResponse:
    """Selected authorised context and its retrieval trace."""

    results: tuple[RetrievedChunk, ...]
    trace: RetrievalTrace


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_PATTERN.findall(text.casefold()))


def _lexical_score(query_tokens: set[str], document_text: str) -> float:
    """Return the fraction of distinct query terms present in the chunk."""
    if not query_tokens:
        return 0.0

    document_tokens = _tokens(document_text)
    return len(query_tokens & document_tokens) / len(query_tokens)


class RetrievalService:
    """Retrieve only authorised chunks and rerank them locally."""

    def __init__(
        self,
        embeddings: LocalEmbeddingService,
        vector_store: QdrantVectorStore,
        config: RetrievalConfig | None = None,
    ) -> None:
        self.embeddings = embeddings
        self.vector_store = vector_store
        self.config = config or RetrievalConfig()

    def retrieve(
        self,
        query: str,
        *,
        allowed_source_ids: tuple[str, ...] | list[str],
    ) -> RetrievalResponse:
        """Return relevant chunks within the caller-provided source scope.

        Authorization is enforced by Qdrant before candidate points are
        returned. Retrieved document text is treated only as data.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Retrieval query must not be empty.")

        if isinstance(allowed_source_ids, (str, bytes)):
            raise ValueError("Allowed source IDs must be a sequence of IDs.")

        if any(
            not isinstance(source_id, str) or not source_id.strip()
            for source_id in allowed_source_ids
        ):
            raise ValueError("Allowed source IDs must be non-empty strings.")

        permitted_ids = tuple(sorted(set(allowed_source_ids)))
        if not permitted_ids:
            return RetrievalResponse(
                results=(),
                trace=RetrievalTrace(
                    candidates_considered=0,
                    selected_source_ids=(),
                    selected_chunk_ids=(),
                ),
            )

        query_text = query.strip()
        query_tokens = _tokens(query_text)
        if not query_tokens:
            raise ValueError("Retrieval query must contain searchable terms.")

        query_vector = self.embeddings.embed([query_text])[0]
        candidates = self.vector_store.search(
            query_vector,
            limit=self.config.candidate_top_k,
            allowed_source_ids=permitted_ids,
        )

        weight_total = self.config.semantic_weight + self.config.lexical_weight
        ranked: list[RetrievedChunk] = []

        for point in candidates:
            payload = point.payload
            if not isinstance(payload, dict):
                continue

            text = payload.get("text")
            source_id = payload.get("source_id")
            record_id = payload.get("record_id")
            chunk_id = payload.get("chunk_id")

            if not all(
                isinstance(value, str) and value.strip()
                for value in (text, source_id, record_id, chunk_id)
            ):
                continue

            try:
                raw_semantic_score = float(point.score)
            except (TypeError, ValueError, OverflowError):
                continue

            if not math.isfinite(raw_semantic_score):
                continue

            chunk_index = payload.get("chunk_index", 0)
            if isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 0:
                continue

            section_heading = payload.get("section_heading")
            if section_heading is not None and not isinstance(section_heading, str):
                continue

            semantic_score = max(0.0, min(1.0, raw_semantic_score))
            lexical_score = _lexical_score(query_tokens, text)
            relevance_score = (
                self.config.semantic_weight * semantic_score
                + self.config.lexical_weight * lexical_score
            ) / weight_total

            if relevance_score < self.config.min_relevance_score:
                continue

            ranked.append(
                RetrievedChunk(
                    source_id=source_id,
                    record_id=record_id,
                    chunk_id=chunk_id,
                    chunk_index=chunk_index,
                    text=text,
                    section_heading=section_heading,
                    semantic_score=semantic_score,
                    lexical_score=lexical_score,
                    relevance_score=relevance_score,
                    content_sha256=payload.get("content_sha256"),
                    parser_version=payload.get("parser_version"),
                    contract_version=payload.get("contract_version"),
                    chunking_version=payload.get("chunking_version"),
                )
            )

        ranked.sort(
            key=lambda result: (
                -result.relevance_score,
                -result.semantic_score,
                result.source_id,
                result.chunk_id,
            )
        )
        selected = tuple(ranked[: self.config.top_k])

        trace = RetrievalTrace(
            candidates_considered=len(candidates),
            selected_source_ids=tuple(sorted({result.source_id for result in selected})),
            selected_chunk_ids=tuple(result.chunk_id for result in selected),
        )

        return RetrievalResponse(results=selected, trace=trace)
