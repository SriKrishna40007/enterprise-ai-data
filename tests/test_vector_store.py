"""Tests for persistent local Qdrant vector storage."""

import hashlib
import uuid

import numpy as np
import pytest

from enterprise_ai_data.chunking import DocumentChunk
from enterprise_ai_data.vector_store import QdrantVectorStore


def make_chunk(
    source_id="source-001",
    record_id="record-001",
    content="Example document chunk",
    index=0,
):
    digest = hashlib.sha256(content.encode()).hexdigest()
    chunk_id = hashlib.sha256(f"{source_id}:{digest}:{index}".encode()).hexdigest()

    return DocumentChunk(
        chunk_id=chunk_id,
        source_id=source_id,
        record_id=record_id,
        content_sha256=digest,
        original_filename="example.txt",
        parser_version="1.0",
        contract_version="1.0",
        chunking_version="1.0",
        chunk_index=index,
        token_start=0,
        token_end=4,
        start_char=0,
        end_char=len(content),
        section_heading=None,
        text=content,
    )


@pytest.fixture
def store(tmp_path):
    instance = QdrantVectorStore(
        tmp_path / "qdrant",
        vector_dimension=4,
    )
    yield instance
    instance.close()


def vector(seed):
    values = np.zeros(4, dtype=np.float32)
    values[seed % 4] = 1.0
    return values


def test_creates_collection_with_expected_configuration(store):
    info = store.client.get_collection(store.collection_name)

    assert info.config.params.vectors.size == 4
    assert info.config.params.vectors.distance.name == "COSINE"
    assert store.count() == 0


def test_upserts_chunk_and_preserves_lineage(store):
    chunk = make_chunk()
    ids = store.upsert_chunks([chunk], np.array([vector(0)]))

    assert len(ids) == 1
    assert uuid.UUID(ids[0])

    result = store.search(vector(0), limit=1)

    assert len(result) == 1
    assert result[0].payload["chunk_id"] == chunk.chunk_id
    assert result[0].payload["source_id"] == chunk.source_id
    assert result[0].payload["record_id"] == chunk.record_id
    assert result[0].payload["content_sha256"] == chunk.content_sha256
    assert result[0].payload["text"] == chunk.text
    assert result[0].payload["chunk_index"] == 0


def test_upsert_is_idempotent(store):
    chunk = make_chunk()
    vectors = np.array([vector(0)])

    first_ids = store.upsert_chunks([chunk], vectors)
    second_ids = store.upsert_chunks([chunk], vectors)

    assert first_ids == second_ids
    assert store.count() == 1
    assert store.count_source("source-001") == 1


def test_replacement_removes_stale_chunks(store):
    old_chunks = [
        make_chunk(content="Old first chunk", index=0),
        make_chunk(content="Old second chunk", index=1),
    ]
    store.upsert_chunks(old_chunks, np.array([vector(0), vector(1)]))

    new_chunks = [
        make_chunk(
            record_id="record-002",
            content="Updated source content",
            index=0,
        )
    ]
    new_ids = store.replace_source(
        "source-001",
        new_chunks,
        np.array([vector(2)]),
    )

    assert store.count_source("source-001") == 1
    assert store.count() == 1
    assert store.search(vector(2), limit=1)[0].id == new_ids[0]


def test_replacement_with_empty_chunks_deletes_source(store):
    chunk = make_chunk()
    store.upsert_chunks([chunk], np.array([vector(0)]))

    deleted_ids = store.replace_source(
        "source-001",
        [],
        np.empty((0, 4), dtype=np.float32),
    )

    assert deleted_ids == []
    assert store.count_source("source-001") == 0
    assert store.count() == 0


def test_replacement_does_not_delete_other_sources(store):
    first = make_chunk(source_id="source-001", content="First source")
    second = make_chunk(source_id="source-002", content="Second source")

    store.upsert_chunks(
        [first, second],
        np.array([vector(0), vector(1)]),
    )

    updated = make_chunk(
        source_id="source-001",
        record_id="record-002",
        content="Updated first source",
    )
    store.replace_source(
        "source-001",
        [updated],
        np.array([vector(2)]),
    )

    assert store.count_source("source-001") == 1
    assert store.count_source("source-002") == 1
    assert store.count() == 2


def test_delete_source_isolated_to_requested_source(store):
    first = make_chunk(source_id="source-001", content="First source")
    second = make_chunk(source_id="source-002", content="Second source")

    store.upsert_chunks(
        [first, second],
        np.array([vector(0), vector(1)]),
    )

    assert store.delete_source("source-001") == 1
    assert store.count_source("source-001") == 0
    assert store.count_source("source-002") == 1


def test_source_filtered_search(store):
    first = make_chunk(source_id="source-001", content="First source")
    second = make_chunk(source_id="source-002", content="Second source")

    store.upsert_chunks(
        [first, second],
        np.array([vector(0), vector(1)]),
    )

    results = store.search(vector(1), limit=5, source_id="source-001")

    assert len(results) == 1
    assert results[0].payload["source_id"] == "source-001"


def test_persistence_survives_client_reopen(tmp_path):
    path = tmp_path / "persistent-qdrant"
    chunk = make_chunk()

    first_store = QdrantVectorStore(path, vector_dimension=4)
    first_store.upsert_chunks([chunk], np.array([vector(0)]))
    first_store.close()

    second_store = QdrantVectorStore(path, vector_dimension=4)
    try:
        assert second_store.count() == 1
        assert second_store.count_source("source-001") == 1
        assert second_store.search(vector(0), limit=1)[0].payload["chunk_id"] == (chunk.chunk_id)
    finally:
        second_store.close()


def test_rejects_wrong_vector_shape(store):
    chunk = make_chunk()

    with pytest.raises(ValueError, match="Expected vector shape"):
        store.upsert_chunks([chunk], np.array([[1.0, 0.0]]))


def test_rejects_non_finite_vectors(store):
    chunk = make_chunk()
    invalid = np.array([[np.nan, 0.0, 0.0, 0.0]])

    with pytest.raises(ValueError, match="non-finite"):
        store.upsert_chunks([chunk], invalid)


def test_rejects_mixed_source_replacement(store):
    first = make_chunk(source_id="source-001")
    second = make_chunk(source_id="source-002")

    with pytest.raises(ValueError, match="must belong"):
        store.replace_source(
            "source-001",
            [first, second],
            np.array([vector(0), vector(1)]),
        )


def test_rejects_invalid_query_vector(store):
    with pytest.raises(ValueError, match="dimensions"):
        store.search([1.0, 0.0], limit=1)


def test_rejects_non_finite_query_vector(store):
    with pytest.raises(ValueError, match="non-finite"):
        store.search([np.nan, 0.0, 0.0, 0.0])


def test_rejects_invalid_search_limit(store):
    with pytest.raises(ValueError, match="positive"):
        store.search(vector(0), limit=0)


def test_rejects_invalid_collection_dimension(tmp_path):
    with pytest.raises(ValueError, match="dimension"):
        QdrantVectorStore(
            tmp_path / "invalid-dimension",
            vector_dimension=0,
        )


def test_rejects_existing_collection_with_wrong_dimension(tmp_path):
    path = tmp_path / "wrong-existing-dimension"

    first = QdrantVectorStore(path, vector_dimension=4)
    first.close()

    with pytest.raises(ValueError, match="Collection dimension"):
        QdrantVectorStore(path, vector_dimension=8)


def test_authorized_search_excludes_unauthorized_semantic_match(store):
    allowed = make_chunk(source_id="source-allowed", content="Permitted document")
    denied = make_chunk(source_id="source-denied", content="Restricted document")

    store.upsert_chunks(
        [allowed, denied],
        np.array([vector(0), vector(1)]),
    )

    results = store.search(
        vector(1),
        limit=5,
        allowed_source_ids=["source-allowed"],
    )

    assert results
    assert {point.payload["source_id"] for point in results} == {"source-allowed"}


def test_empty_authorization_scope_fails_closed(store):
    chunk = make_chunk(source_id="source-private")
    store.upsert_chunks([chunk], np.array([vector(0)]))

    assert (
        store.search(
            vector(0),
            limit=5,
            allowed_source_ids=[],
        )
        == []
    )


def test_authorization_scope_intersects_single_source_filter(store):
    first = make_chunk(source_id="source-001", content="First document")
    second = make_chunk(source_id="source-002", content="Second document")
    store.upsert_chunks(
        [first, second],
        np.array([vector(0), vector(1)]),
    )

    results = store.search(
        vector(0),
        limit=5,
        source_id="source-001",
        allowed_source_ids=["source-002"],
    )

    assert results == []


@pytest.mark.parametrize(
    "allowed_source_ids",
    [
        [""],
        ["source-001", None],
        ["source-001", 42],
    ],
)
def test_rejects_malformed_authorization_scope(store, allowed_source_ids):
    with pytest.raises(ValueError, match="Allowed source IDs"):
        store.search(
            vector(0),
            limit=5,
            allowed_source_ids=allowed_source_ids,
        )
