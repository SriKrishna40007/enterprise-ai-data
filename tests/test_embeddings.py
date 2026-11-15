"""Unit tests for the local embedding service."""

import re

import numpy as np
import pytest

from enterprise_ai_data.embeddings import LocalEmbeddingService


class FakeTokenizer:
    pattern = re.compile(r"\w+|[^\w\s]", re.UNICODE)

    def __call__(self, text, *, add_special_tokens, truncation):
        matches = list(self.pattern.finditer(text))
        count = len(matches) + (2 if add_special_tokens else 0)

        return {"input_ids": list(range(count))}


class FakeEmbeddingModel:
    tokenizer = FakeTokenizer()
    max_seq_length = 8

    def __init__(self, dimension=4, output=None):
        self.dimension = dimension
        self.output = output
        self.calls = []

    def get_embedding_dimension(self):
        return self.dimension

    def encode(self, sentences, **kwargs):
        self.calls.append((list(sentences), kwargs))

        if self.output is not None:
            return self.output

        vectors = np.tile(
            np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32),
            (len(sentences), 1),
        )
        return vectors


def make_service(model=None, **kwargs):
    expected_dimension = kwargs.pop("expected_dimension", 4)
    return LocalEmbeddingService(
        "unused-injected-model",
        expected_dimension=expected_dimension,
        model=model or FakeEmbeddingModel(),
        **kwargs,
    )


def test_generates_normalized_float32_embeddings():
    service = make_service()

    result = service.embed(["first document", "second document"])

    assert result.shape == (2, 4)
    assert result.dtype == np.float32
    assert np.isfinite(result).all()
    np.testing.assert_allclose(np.linalg.norm(result, axis=1), [1.0, 1.0])


def test_empty_batch_returns_correct_shape_without_model_call():
    model = FakeEmbeddingModel()
    service = make_service(model)

    result = service.embed([])

    assert result.shape == (0, 4)
    assert result.dtype == np.float32
    assert model.calls == []


def test_batches_respect_configured_batch_size():
    model = FakeEmbeddingModel()
    service = make_service(model, batch_size=2)

    result = service.embed(["one", "two", "three", "four", "five"])

    assert result.shape == (5, 4)
    assert [len(call[0]) for call in model.calls] == [2, 2, 1]


def test_encode_requests_normalized_numpy_output():
    model = FakeEmbeddingModel()
    service = make_service(model)

    service.embed(["one document"])

    kwargs = model.calls[0][1]
    assert kwargs["normalize_embeddings"] is True
    assert kwargs["convert_to_numpy"] is True
    assert kwargs["show_progress_bar"] is False


def test_rejects_empty_text():
    service = make_service()

    with pytest.raises(ValueError, match="must not be empty"):
        service.embed(["   "])


def test_rejects_non_string_text():
    service = make_service()

    with pytest.raises(TypeError, match="must be a string"):
        service.embed([123])


def test_rejects_text_over_model_sequence_limit():
    service = make_service()

    with pytest.raises(ValueError, match="model limit is 8"):
        service.embed(["one two three four five six seven"])


def test_rejects_non_list_input():
    service = make_service()

    with pytest.raises(TypeError, match="must be provided as a list"):
        service.embed("one document")


def test_rejects_invalid_batch_size():
    with pytest.raises(ValueError, match="Batch size"):
        make_service(batch_size=0)


def test_rejects_invalid_expected_dimension():
    with pytest.raises(ValueError, match="dimension"):
        make_service(expected_dimension=0)


def test_rejects_model_dimension_mismatch():
    model = FakeEmbeddingModel(dimension=3)

    with pytest.raises(ValueError, match="Unexpected embedding dimension"):
        make_service(model)


def test_rejects_wrong_output_shape():
    model = FakeEmbeddingModel(
        output=np.ones((1, 3), dtype=np.float32),
    )
    service = make_service(model)

    with pytest.raises(ValueError, match="Unexpected embedding shape"):
        service.embed(["one document"])


def test_rejects_non_finite_output():
    model = FakeEmbeddingModel(
        output=np.array([[np.nan, 0.0, 0.0, 0.0]], dtype=np.float32),
    )
    service = make_service(model)

    with pytest.raises(ValueError, match="non-finite"):
        service.embed(["one document"])


def test_rejects_unnormalized_output():
    model = FakeEmbeddingModel(
        output=np.array([[2.0, 0.0, 0.0, 0.0]], dtype=np.float32),
    )
    service = make_service(model)

    with pytest.raises(ValueError, match="not normalized"):
        service.embed(["one document"])


def test_model_directory_is_required_without_injected_model():
    with pytest.raises(FileNotFoundError, match="does not exist"):
        LocalEmbeddingService("missing-local-model")
