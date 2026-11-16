"""Local persistent Qdrant storage for document chunk embeddings."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from qdrant_client import QdrantClient, models

from enterprise_ai_data.chunking import DocumentChunk

DEFAULT_COLLECTION = "document_chunks"
DEFAULT_VECTOR_DIMENSION = 384
SCROLL_PAGE_SIZE = 256


class QdrantVectorStore:
    """Persistent local vector store with source-level lineage operations."""

    def __init__(
        self,
        storage_path: str | Path,
        *,
        collection_name: str = DEFAULT_COLLECTION,
        vector_dimension: int = DEFAULT_VECTOR_DIMENSION,
    ) -> None:
        if vector_dimension <= 0:
            raise ValueError("Vector dimension must be positive.")
        if not collection_name.strip():
            raise ValueError("Collection name must not be empty.")

        self.storage_path = Path(storage_path).expanduser().resolve()
        self.collection_name = collection_name
        self.vector_dimension = vector_dimension

        self.storage_path.mkdir(parents=True, exist_ok=True)
        self.client = QdrantClient(path=str(self.storage_path))

        if not self.client.collection_exists(collection_name):
            self.client.create_collection(
                collection_name=collection_name,
                vectors_config=models.VectorParams(
                    size=vector_dimension,
                    distance=models.Distance.COSINE,
                ),
            )
        else:
            self._validate_existing_collection()

    def _validate_existing_collection(self) -> None:
        collection = self.client.get_collection(self.collection_name)
        vector_config = collection.config.params.vectors

        if isinstance(vector_config, dict):
            raise ValueError("Named Qdrant vectors are not supported by this store.")

        if vector_config.size != self.vector_dimension:
            raise ValueError(
                f"Collection dimension is {vector_config.size}; "
                f"configured dimension is {self.vector_dimension}."
            )

        if vector_config.distance != models.Distance.COSINE:
            raise ValueError("Collection must use cosine distance.")

    @staticmethod
    def point_id_for_chunk(chunk_id: str) -> str:
        """Map a deterministic SHA-256 chunk ID to a stable Qdrant UUID."""
        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("Chunk ID must not be empty.")

        return str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"enterprise-ai-data:chunk:{chunk_id}",
            )
        )

    def _validate_vectors(
        self,
        chunks: Sequence[DocumentChunk],
        vectors: NDArray[np.floating],
    ) -> NDArray[np.float32]:
        array = np.asarray(vectors, dtype=np.float32)

        expected_shape = (len(chunks), self.vector_dimension)
        if array.shape != expected_shape:
            raise ValueError(f"Expected vector shape {expected_shape}; received {array.shape}.")

        if not np.isfinite(array).all():
            raise ValueError("Vectors contain non-finite values.")

        for chunk in chunks:
            if not chunk.chunk_id or not chunk.source_id:
                raise ValueError("Every chunk requires a chunk ID and source ID.")

        return array

    @staticmethod
    def _source_filter(source_id: str) -> models.Filter:
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("Source ID must not be empty.")

        return models.Filter(
            must=[
                models.FieldCondition(
                    key="source_id",
                    match=models.MatchValue(value=source_id),
                )
            ]
        )

    def _source_point_ids(self, source_id: str) -> list[str]:
        point_ids: list[str] = []
        offset = None

        while True:
            records, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=self._source_filter(source_id),
                limit=SCROLL_PAGE_SIZE,
                offset=offset,
                with_payload=False,
                with_vectors=False,
            )
            point_ids.extend(str(record.id) for record in records)

            if offset is None:
                break

        return point_ids

    def upsert_chunks(
        self,
        chunks: Sequence[DocumentChunk],
        vectors: NDArray[np.floating],
    ) -> list[str]:
        """Insert or replace chunk points using stable IDs."""
        array = self._validate_vectors(chunks, vectors)

        if not chunks:
            return []

        points = [
            models.PointStruct(
                id=self.point_id_for_chunk(chunk.chunk_id),
                vector=vector.tolist(),
                payload=asdict(chunk),
            )
            for chunk, vector in zip(chunks, array, strict=True)
        ]

        self.client.upsert(
            collection_name=self.collection_name,
            points=points,
            wait=True,
        )

        return [str(point.id) for point in points]

    def replace_source(
        self,
        source_id: str,
        chunks: Sequence[DocumentChunk],
        vectors: NDArray[np.floating],
    ) -> list[str]:
        """Upsert a source version, then remove its stale chunk points.

        New points are written before old points are deleted. If upsert fails,
        existing indexed points are preserved.
        """
        self._source_filter(source_id)

        if any(chunk.source_id != source_id for chunk in chunks):
            raise ValueError("All replacement chunks must belong to the source.")

        new_vectors = self._validate_vectors(chunks, vectors)
        previous_ids = set(self._source_point_ids(source_id))

        new_ids = self.upsert_chunks(chunks, new_vectors)
        stale_ids = previous_ids - set(new_ids)

        if stale_ids:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=list(stale_ids),
                wait=True,
            )

        return new_ids

    def delete_source(self, source_id: str) -> int:
        """Delete every indexed chunk belonging to one source."""
        point_ids = self._source_point_ids(source_id)

        if point_ids:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=point_ids,
                wait=True,
            )

        return len(point_ids)

    def count_source(self, source_id: str) -> int:
        """Return the exact number of indexed chunks for one source."""
        result = self.client.count(
            collection_name=self.collection_name,
            count_filter=self._source_filter(source_id),
            exact=True,
        )
        return result.count

    def count(self) -> int:
        """Return the exact total number of indexed chunks."""
        return self.client.count(
            collection_name=self.collection_name,
            exact=True,
        ).count

    def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 5,
        source_id: str | None = None,
        allowed_source_ids: Sequence[str] | None = None,
    ) -> list[models.ScoredPoint]:
        """Search vectors with optional source and authorization filters.

        When allowed_source_ids is supplied, Qdrant applies the allowlist
        before returning points. An empty allowlist fails closed.
        """
        if limit <= 0:
            raise ValueError("Search limit must be positive.")

        vector = np.asarray(query_vector, dtype=np.float32)

        if vector.shape != (self.vector_dimension,):
            raise ValueError(f"Query vector must have {self.vector_dimension} dimensions.")

        if not np.isfinite(vector).all():
            raise ValueError("Query vector contains non-finite values.")

        conditions = []

        if source_id is not None:
            conditions.extend(self._source_filter(source_id).must or [])

        if allowed_source_ids is not None:
            if isinstance(allowed_source_ids, (str, bytes)):
                raise ValueError("Allowed source IDs must be a sequence of IDs.")

            if any(not isinstance(item, str) or not item.strip() for item in allowed_source_ids):
                raise ValueError("Allowed source IDs must be non-empty strings.")

            permitted_ids = sorted(set(allowed_source_ids))

            if not permitted_ids:
                return []

            conditions.append(
                models.FieldCondition(
                    key="source_id",
                    match=models.MatchAny(any=permitted_ids),
                )
            )

        query_filter = models.Filter(must=conditions) if conditions else None

        result = self.client.query_points(
            collection_name=self.collection_name,
            query=vector.tolist(),
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
            with_vectors=False,
        )

        return result.points

    def close(self) -> None:
        """Close the local Qdrant client."""
        self.client.close()
