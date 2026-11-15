"""Orchestrate B05 ingestion records into a local vector index."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from enterprise_ai_data.chunking import (
    ChunkingConfig,
    DocumentChunk,
    chunk_document,
)
from enterprise_ai_data.embeddings import LocalEmbeddingService
from enterprise_ai_data.ingestion import (
    DocumentIngestionService,
    IngestionResult,
)
from enterprise_ai_data.vector_store import QdrantVectorStore

ELIGIBLE_STATUSES = frozenset({"accepted", "changed", "duplicate"})


@dataclass(frozen=True)
class IndexResult:
    """Outcome of indexing one ingestion record."""

    source_id: str
    record_id: str | None
    status: str
    chunk_count: int
    point_ids: tuple[str, ...]


class DocumentIndexingService:
    """Connect immutable B05 Bronze records to chunking and vector storage."""

    def __init__(
        self,
        ingestion: DocumentIngestionService,
        embeddings: LocalEmbeddingService,
        vector_store: QdrantVectorStore,
        *,
        chunking_config: ChunkingConfig | None = None,
    ) -> None:
        self.ingestion = ingestion
        self.embeddings = embeddings
        self.vector_store = vector_store
        self.chunking_config = chunking_config or ChunkingConfig(
            max_sequence_length=embeddings.max_sequence_length
        )

        if (
            self.chunking_config.target_chunk_tokens + self.chunking_config.special_token_reserve
            > embeddings.max_sequence_length
        ):
            raise ValueError("Chunk size exceeds the embedding model's sequence limit.")

        if embeddings.embedding_dimension != vector_store.vector_dimension:
            raise ValueError("Embedding and vector-store dimensions do not match.")

    @staticmethod
    def _value(
        record: IngestionResult | Mapping[str, object],
        field: str,
    ) -> object:
        if isinstance(record, Mapping):
            return record.get(field)
        return getattr(record, field, None)

    @classmethod
    def _required_text(
        cls,
        record: IngestionResult | Mapping[str, object],
        field: str,
    ) -> str:
        value = cls._value(record, field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Ingestion record has no valid {field}.")
        return value

    def _read_bronze_record(
        self,
        record: IngestionResult | Mapping[str, object],
    ) -> tuple[str, str, str, str, str, str, str]:
        """Read and verify the immutable Bronze source before processing."""
        source_id = self._required_text(record, "source_id")
        record_id = self._required_text(record, "record_id")
        filename = self._required_text(record, "original_filename")
        expected_hash = self._required_text(record, "content_sha256")
        parser_version = self._required_text(record, "parser_version")
        contract_version = self._required_text(record, "contract_version")
        bronze_path = self._required_text(record, "bronze_path")

        bronze_root = self.ingestion.bronze_dir.resolve()
        path = Path(bronze_path).resolve()

        try:
            path.relative_to(bronze_root)
        except ValueError as exc:
            raise ValueError(
                "The ingestion record's Bronze path is outside configured Bronze storage."
            ) from exc

        if not path.is_file():
            raise FileNotFoundError("The ingestion record's Bronze file is missing.")

        original_bytes = path.read_bytes()
        actual_hash = hashlib.sha256(original_bytes).hexdigest()

        if actual_hash != expected_hash:
            raise ValueError("Bronze content SHA-256 does not match ingestion lineage.")

        try:
            text = original_bytes.decode("utf-8-sig", errors="strict").strip()
        except UnicodeDecodeError as exc:
            raise ValueError("Bronze content is not valid UTF-8.") from exc

        if not text:
            raise ValueError("Bronze content contains no usable text.")

        return (
            source_id,
            record_id,
            filename,
            expected_hash,
            parser_version,
            contract_version,
            text,
        )

    def index_record(
        self,
        record: IngestionResult | Mapping[str, object],
    ) -> IndexResult:
        """Index one accepted, changed or duplicate B05 ingestion record."""
        source_id = self._required_text(record, "source_id")
        record_id_value = self._value(record, "record_id")
        record_id = record_id_value if isinstance(record_id_value, str) else None
        status = self._value(record, "status")

        if status not in ELIGIBLE_STATUSES:
            return IndexResult(
                source_id=source_id,
                record_id=record_id,
                status="skipped",
                chunk_count=0,
                point_ids=(),
            )

        (
            source_id,
            record_id,
            filename,
            content_hash,
            parser_version,
            contract_version,
            text,
        ) = self._read_bronze_record(record)

        chunks: list[DocumentChunk] = chunk_document(
            text=text,
            source_id=source_id,
            record_id=record_id,
            content_sha256=content_hash,
            original_filename=filename,
            parser_version=parser_version,
            contract_version=contract_version,
            tokenizer=self.embeddings.model.tokenizer,
            config=self.chunking_config,
        )

        vectors = self.embeddings.embed([chunk.text for chunk in chunks])

        point_ids = self.vector_store.replace_source(
            source_id,
            chunks,
            vectors,
        )

        return IndexResult(
            source_id=source_id,
            record_id=record_id,
            status="indexed",
            chunk_count=len(chunks),
            point_ids=tuple(point_ids),
        )

    def index_latest(self, source_id: str) -> IndexResult:
        """Index the latest eligible record for one source."""
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("Source ID must not be empty.")

        records = self.ingestion.list_records(source_id)
        eligible = [record for record in records if record.get("status") in ELIGIBLE_STATUSES]

        if not eligible:
            return IndexResult(
                source_id=source_id,
                record_id=None,
                status="no_eligible_record",
                chunk_count=0,
                point_ids=(),
            )

        latest = max(
            eligible,
            key=lambda record: (
                str(record.get("ingested_at_utc", "")),
                str(record.get("record_id", "")),
            ),
        )
        return self.index_record(latest)

    def index_all_latest(self) -> list[IndexResult]:
        """Index the latest eligible ingestion record for every source."""
        latest_by_source: dict[str, Mapping[str, object]] = {}

        for record in self.ingestion.list_records():
            source_id = record.get("source_id")
            if not isinstance(source_id, str) or record.get("status") not in ELIGIBLE_STATUSES:
                continue

            current = latest_by_source.get(source_id)
            record_key = (
                str(record.get("ingested_at_utc", "")),
                str(record.get("record_id", "")),
            )
            current_key = (
                (
                    str(current.get("ingested_at_utc", "")),
                    str(current.get("record_id", "")),
                )
                if current is not None
                else None
            )

            if current_key is None or record_key > current_key:
                latest_by_source[source_id] = record

        return [self.index_record(record) for _, record in sorted(latest_by_source.items())]

    def delete_source(self, source_id: str) -> int:
        """Remove all indexed chunks for a source."""
        return self.vector_store.delete_source(source_id)

    def retrieval_ready(self) -> bool:
        """Confirm the embedding and vector-store contracts are compatible."""
        if self.embeddings.embedding_dimension != self.vector_store.vector_dimension:
            return False

        try:
            self.vector_store.client.get_collection(self.vector_store.collection_name)
            self.vector_store.count()
        except Exception:
            return False

        return True
