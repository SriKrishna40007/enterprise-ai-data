"""Offline, CPU-first text embedding service."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

DEFAULT_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_EMBEDDING_DIMENSION = 384


class EmbeddingModel(Protocol):
    """Minimum model interface required by the embedding service."""

    tokenizer: object
    max_seq_length: int

    def get_embedding_dimension(self) -> int: ...

    def encode(self, sentences: list[str], **kwargs: object) -> object: ...


class LocalEmbeddingService:
    """Generate normalized embeddings from an explicitly cached local model."""

    def __init__(
        self,
        model_path: str | Path,
        *,
        batch_size: int = 32,
        expected_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        model: EmbeddingModel | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("Batch size must be positive.")
        if expected_dimension <= 0:
            raise ValueError("Expected embedding dimension must be positive.")

        self.model_path = Path(model_path).expanduser().resolve()
        self.batch_size = batch_size
        self.expected_dimension = expected_dimension

        if model is None:
            if not self.model_path.is_dir():
                raise FileNotFoundError(
                    f"Local embedding model directory does not exist: {self.model_path}"
                )

            # Prevent accidental remote access during model initialization.
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"

            from sentence_transformers import SentenceTransformer

            self.model = SentenceTransformer(
                str(self.model_path),
                device="cpu",
                local_files_only=True,
            )
        else:
            self.model = model

        self.embedding_dimension = int(self.model.get_embedding_dimension())

        if self.embedding_dimension != self.expected_dimension:
            raise ValueError(
                "Unexpected embedding dimension: "
                f"expected {self.expected_dimension}, "
                f"received {self.embedding_dimension}."
            )

        self.max_sequence_length = int(self.model.max_seq_length)

        if self.max_sequence_length <= 0:
            raise ValueError("Model maximum sequence length must be positive.")

    def _validate_texts(self, texts: list[str]) -> None:
        for index, text in enumerate(texts):
            if not isinstance(text, str):
                raise TypeError(f"Input at index {index} must be a string.")
            if not text.strip():
                raise ValueError(f"Input at index {index} must not be empty.")

            encoded = self.model.tokenizer(
                text,
                add_special_tokens=True,
                truncation=False,
            )
            token_count = len(encoded["input_ids"])

            if token_count > self.max_sequence_length:
                raise ValueError(
                    f"Input at index {index} contains {token_count} tokens; "
                    f"model limit is {self.max_sequence_length}. "
                    "Chunk the document before embedding."
                )

    def embed(self, texts: list[str]) -> NDArray[np.float32]:
        """Return one normalized float32 embedding per input text."""
        if not isinstance(texts, list):
            raise TypeError("Embedding inputs must be provided as a list.")

        if not texts:
            return np.empty((0, self.embedding_dimension), dtype=np.float32)

        self._validate_texts(texts)

        batches: list[NDArray[np.float32]] = []

        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]

            result = self.model.encode(
                batch,
                batch_size=self.batch_size,
                show_progress_bar=False,
                convert_to_numpy=True,
                normalize_embeddings=True,
            )

            vectors = np.asarray(result, dtype=np.float32)

            if vectors.ndim != 2:
                raise ValueError("Embedding model must return a two-dimensional array.")

            expected_shape = (len(batch), self.embedding_dimension)
            if vectors.shape != expected_shape:
                raise ValueError(
                    f"Unexpected embedding shape: expected {expected_shape}, "
                    f"received {vectors.shape}."
                )

            if not np.isfinite(vectors).all():
                raise ValueError("Embedding output contains non-finite values.")

            norms = np.linalg.norm(vectors, axis=1)
            if not np.allclose(norms, 1.0, atol=1e-4):
                raise ValueError("Embedding output is not normalized.")

            batches.append(vectors)

        return np.concatenate(batches, axis=0).astype(np.float32, copy=False)
