"""Integration tests for B05-to-B06 document indexing."""

import re
from pathlib import Path

import numpy as np
import pytest

from enterprise_ai_data.chunking import ChunkingConfig
from enterprise_ai_data.embeddings import LocalEmbeddingService
from enterprise_ai_data.indexing import DocumentIndexingService
from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.vector_store import QdrantVectorStore


class FakeTokenizer:
    """Small deterministic tokenizer supporting offset mappings."""

    def __call__(
        self,
        text,
        *,
        add_special_tokens=False,
        return_offsets_mapping=False,
        truncation=False,
    ):
        matches = list(re.finditer(r"\S+", text))
        result = {"input_ids": list(range(len(matches)))}

        if add_special_tokens:
            result["input_ids"] = [0, *result["input_ids"], 1]

        if return_offsets_mapping:
            result["offset_mapping"] = [(match.start(), match.end()) for match in matches]

        return result


class FakeEmbeddingModel:
    """Deterministic four-dimensional embedding model for tests."""

    tokenizer = FakeTokenizer()
    max_seq_length = 64

    def get_embedding_dimension(self):
        return 4

    def encode(self, sentences, **kwargs):
        vectors = []
        for text in sentences:
            vector = np.array(
                [
                    float(len(text) + 1),
                    float(len(text.split()) + 1),
                    1.0,
                    2.0,
                ],
                dtype=np.float32,
            )
            vector /= np.linalg.norm(vector)
            vectors.append(vector)
        return np.asarray(vectors, dtype=np.float32)


@pytest.fixture
def pipeline(tmp_path: Path):
    data_dir = tmp_path / "data"
    ingestion = DocumentIngestionService(data_dir)

    embeddings = LocalEmbeddingService(
        tmp_path / "unused-model",
        model=FakeEmbeddingModel(),
        batch_size=2,
        expected_dimension=4,
    )

    vector_store = QdrantVectorStore(
        tmp_path / "vector_store",
        vector_dimension=4,
    )

    service = DocumentIndexingService(
        ingestion,
        embeddings,
        vector_store,
        chunking_config=ChunkingConfig(
            target_chunk_tokens=10,
            overlap_tokens=2,
            min_chunk_tokens=2,
            max_sequence_length=64,
            special_token_reserve=2,
        ),
    )

    yield ingestion, embeddings, vector_store, service

    vector_store.close()


def document_text(prefix="original"):
    return (
        f"{prefix} document contains enough words to create multiple "
        "chunks with useful overlap and deterministic metadata for testing "
        "the complete local indexing pipeline."
    )


def ingest(ingestion, source_id="source-001", text=None, filename="notes.txt"):
    return ingestion.ingest_bytes(
        source_id=source_id,
        filename=filename,
        content=(text or document_text()).encode("utf-8"),
        declared_media_type="text/plain" if filename.endswith(".txt") else "text/markdown",
    )


def test_indexes_accepted_record_and_preserves_bronze(pipeline):
    ingestion, embeddings, store, service = pipeline
    result = ingest(ingestion)
    original_bytes = Path(result.bronze_path).read_bytes()

    indexed = service.index_record(result)

    assert indexed.status == "indexed"
    assert indexed.record_id == result.record_id
    assert indexed.chunk_count > 0
    assert len(indexed.point_ids) == indexed.chunk_count
    assert store.count_source("source-001") == indexed.chunk_count
    assert Path(result.bronze_path).read_bytes() == original_bytes

    query = embeddings.embed(["original document"])[0]
    matches = store.search(query, source_id="source-001")

    assert matches
    assert matches[0].payload["source_id"] == "source-001"
    assert matches[0].payload["record_id"] == result.record_id
    assert matches[0].payload["content_sha256"] == result.content_sha256
    assert matches[0].payload["original_filename"] == "notes.txt"


def test_rejected_record_is_skipped_without_indexing(pipeline):
    ingestion, _, store, service = pipeline
    result = ingest(
        ingestion,
        text="",
    )

    assert result.status == "accepted"

    rejected = ingestion.ingest_bytes(
        source_id="rejected-source",
        filename="unsupported.pdf",
        content=b"%PDF",
    )

    indexed = service.index_record(rejected)

    assert indexed.status == "skipped"
    assert indexed.chunk_count == 0
    assert store.count_source("rejected-source") == 0


def test_duplicate_reindex_is_idempotent(pipeline):
    ingestion, _, store, service = pipeline
    first = ingest(ingestion)
    duplicate = ingest(ingestion)

    assert first.status == "accepted"
    assert duplicate.status == "duplicate"

    first_index = service.index_record(first)
    second_index = service.index_record(duplicate)

    assert first_index.point_ids == second_index.point_ids
    assert store.count_source("source-001") == first_index.chunk_count


def test_changed_source_replaces_stale_chunks(pipeline):
    ingestion, _, store, service = pipeline
    first = ingest(ingestion, text=document_text("first"))
    first_index = service.index_record(first)

    second = ingest(ingestion, text=document_text("second version"))
    assert second.status == "changed"

    second_index = service.index_record(second)

    assert second_index.status == "indexed"
    assert second_index.record_id == second.record_id
    assert store.count_source("source-001") == second_index.chunk_count
    assert set(first_index.point_ids).isdisjoint(second_index.point_ids)


def test_latest_index_uses_latest_eligible_version(pipeline):
    ingestion, _, store, service = pipeline
    first = ingest(ingestion, text=document_text("first"))
    second = ingest(ingestion, text=document_text("latest"))

    assert first.status == "accepted"
    assert second.status == "changed"

    indexed = service.index_latest("source-001")

    assert indexed.status == "indexed"
    assert indexed.record_id == second.record_id
    assert store.count_source("source-001") == indexed.chunk_count


def test_latest_eligible_version_survives_newer_rejected_record(pipeline):
    ingestion, _, store, service = pipeline
    accepted = ingest(ingestion)
    original_index = service.index_record(accepted)

    rejected = ingestion.ingest_bytes(
        source_id="source-001",
        filename="unsupported.pdf",
        content=b"%PDF",
    )
    assert rejected.status == "rejected"

    latest = service.index_latest("source-001")

    assert latest.record_id == accepted.record_id
    assert latest.point_ids == original_index.point_ids
    assert store.count_source("source-001") == original_index.chunk_count


def test_index_all_latest_indexes_each_eligible_source(pipeline):
    ingestion, _, store, service = pipeline
    ingest(ingestion, source_id="source-A")
    ingest(ingestion, source_id="source-B")
    ingestion.ingest_bytes(
        source_id="source-C",
        filename="unsupported.pdf",
        content=b"%PDF",
    )

    results = service.index_all_latest()

    assert [result.source_id for result in results] == ["source-A", "source-B"]
    assert all(result.status == "indexed" for result in results)
    assert store.count_source("source-A") > 0
    assert store.count_source("source-B") > 0
    assert store.count_source("source-C") == 0


def test_delete_source_removes_its_indexed_chunks(pipeline):
    ingestion, _, store, service = pipeline
    result = ingest(ingestion)
    indexed = service.index_record(result)

    deleted = service.delete_source("source-001")

    assert deleted == indexed.chunk_count
    assert store.count_source("source-001") == 0


def test_bronze_hash_mismatch_prevents_indexing(pipeline):
    ingestion, _, store, service = pipeline
    result = ingest(ingestion)
    Path(result.bronze_path).write_bytes(b"tampered content")

    with pytest.raises(ValueError, match="SHA-256"):
        service.index_record(result)

    assert store.count_source("source-001") == 0


def test_missing_bronze_file_prevents_indexing(pipeline):
    ingestion, _, store, service = pipeline
    result = ingest(ingestion)
    Path(result.bronze_path).unlink()

    with pytest.raises(FileNotFoundError, match="Bronze file"):
        service.index_record(result)

    assert store.count_source("source-001") == 0


def test_retrieval_readiness_and_empty_source_result(pipeline):
    ingestion, _, store, service = pipeline

    assert service.retrieval_ready()
    assert store.count() == 0

    result = service.index_latest("missing-source")

    assert result.status == "no_eligible_record"
    assert result.chunk_count == 0


def test_embedding_and_vector_dimension_mismatch_is_rejected(tmp_path):
    ingestion = DocumentIngestionService(tmp_path / "data")
    embeddings = LocalEmbeddingService(
        tmp_path / "unused-model",
        model=FakeEmbeddingModel(),
        expected_dimension=4,
    )
    store = QdrantVectorStore(
        tmp_path / "vector_store",
        vector_dimension=5,
    )

    try:
        with pytest.raises(ValueError, match="dimensions do not match"):
            DocumentIndexingService(
                ingestion,
                embeddings,
                store,
                chunking_config=ChunkingConfig(
                    target_chunk_tokens=50,
                    overlap_tokens=5,
                    min_chunk_tokens=2,
                    max_sequence_length=64,
                ),
            )
    finally:
        store.close()


def test_bronze_path_outside_configured_storage_is_rejected(pipeline, tmp_path):
    ingestion, _, store, service = pipeline
    result = ingest(ingestion)
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("Not a Bronze document.", encoding="utf-8")

    record = result.to_dict()
    record["bronze_path"] = str(outside_file)

    with pytest.raises(ValueError, match="outside configured Bronze storage"):
        service.index_record(record)

    assert store.count_source("source-001") == 0


def test_retrieval_readiness_fails_when_qdrant_is_unavailable(pipeline, monkeypatch):
    _, _, store, service = pipeline

    def fail_count():
        raise RuntimeError("Qdrant unavailable")

    monkeypatch.setattr(store, "count", fail_count)

    assert not service.retrieval_ready()


def test_indexed_document_can_be_retrieved_with_authorized_scope(pipeline):
    from enterprise_ai_data.retrieval import RetrievalConfig, RetrievalService

    ingestion, embeddings, store, indexing = pipeline
    record = ingest(ingestion, source_id="source-retrieval-integration")

    indexed = indexing.index_record(record)
    assert indexed.status == "indexed"

    retrieval = RetrievalService(
        embeddings,
        store,
        RetrievalConfig(
            candidate_top_k=20,
            top_k=5,
            min_relevance_score=0.0,
        ),
    )

    response = retrieval.retrieve(
        "original document contains enough words",
        allowed_source_ids=["source-retrieval-integration"],
    )

    assert response.results
    assert all(item.source_id == "source-retrieval-integration" for item in response.results)
    assert response.trace.selected_chunk_ids
    assert set(response.trace.selected_chunk_ids) == {item.chunk_id for item in response.results}
    assert response.trace.candidates_considered >= len(response.results)
