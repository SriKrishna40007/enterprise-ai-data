"""Tests for token-aware chunking and source lineage."""

import re

import pytest

from enterprise_ai_data.chunking import (
    CHUNKING_VERSION,
    ChunkingConfig,
    chunk_document,
)


class FakeTokenizer:
    """Deterministic offset tokenizer for tests; no model download required."""

    pattern = re.compile(r"\w+|[^\w\s]", re.UNICODE)

    def __call__(
        self,
        text,
        *,
        add_special_tokens,
        return_offsets_mapping,
        truncation,
    ):
        assert add_special_tokens is False
        assert return_offsets_mapping is True
        assert truncation is False

        matches = list(self.pattern.finditer(text))

        return {
            "input_ids": list(range(len(matches))),
            "offset_mapping": [(match.start(), match.end()) for match in matches],
        }


@pytest.fixture
def tokenizer():
    return FakeTokenizer()


def make_chunks(text, tokenizer, filename="notes.txt", config=None):
    import hashlib

    return chunk_document(
        text=text,
        source_id="source-001",
        record_id="record-001",
        content_sha256=(
            hashlib.sha256(text.encode()).hexdigest() if isinstance(text, str) else "0" * 64
        ),
        original_filename=filename,
        parser_version="1.0",
        contract_version="1.0",
        tokenizer=tokenizer,
        config=config,
    )


def test_default_chunking_configuration():
    config = ChunkingConfig()

    assert config.target_chunk_tokens == 220
    assert config.overlap_tokens == 40
    assert config.min_chunk_tokens == 20
    assert config.max_sequence_length == 256


@pytest.mark.parametrize(
    "arguments",
    [
        {"target_chunk_tokens": 0},
        {"overlap_tokens": -1},
        {"target_chunk_tokens": 10, "overlap_tokens": 10},
        {"min_chunk_tokens": 0},
        {"min_chunk_tokens": 221},
        {"target_chunk_tokens": 255},
    ],
)
def test_invalid_chunking_configuration_is_rejected(arguments):
    with pytest.raises(ValueError):
        ChunkingConfig(**arguments)


def test_long_document_is_split_with_expected_overlap(tokenizer):
    text = "one two three four five six seven eight nine ten"
    config = ChunkingConfig(
        target_chunk_tokens=4,
        overlap_tokens=1,
        min_chunk_tokens=2,
    )

    chunks = make_chunks(text, tokenizer, config=config)

    assert len(chunks) == 3
    assert [chunk.token_end - chunk.token_start for chunk in chunks] == [4, 4, 4]

    first_tokens = chunks[0].text.split()
    second_tokens = chunks[1].text.split()

    assert first_tokens[-1] == second_tokens[0] == "four"


def test_short_document_is_not_discarded(tokenizer):
    chunks = make_chunks("short document", tokenizer)

    assert len(chunks) == 1
    assert chunks[0].text == "short document"


def test_final_tokens_are_not_dropped(tokenizer):
    text = "one two three four five six seven"
    config = ChunkingConfig(
        target_chunk_tokens=4,
        overlap_tokens=1,
        min_chunk_tokens=2,
    )

    chunks = make_chunks(text, tokenizer, config=config)

    assert chunks[-1].text.endswith("seven")
    assert chunks[-1].end_char == len(text)


def test_markdown_headings_are_preserved_as_section_metadata(tokenizer):
    text = (
        "# Access Policy\n"
        "Employees must use approved accounts.\n"
        "## Exceptions\n"
        "Temporary access requires approval."
    )

    config = ChunkingConfig(
        target_chunk_tokens=100,
        overlap_tokens=10,
        min_chunk_tokens=5,
    )

    chunks = make_chunks(text, tokenizer, filename="policy.md", config=config)

    assert len(chunks) == 2
    assert chunks[0].section_heading == "Access Policy"
    assert chunks[1].section_heading == "Exceptions"
    assert chunks[0].text.startswith("# Access Policy")
    assert chunks[1].text.startswith("## Exceptions")


def test_markdown_preamble_has_no_fabricated_heading(tokenizer):
    text = "Introductory text.\n# Main Section\nSection body."

    chunks = make_chunks(text, tokenizer, filename="policy.md")

    assert chunks[0].section_heading is None
    assert chunks[1].section_heading == "Main Section"


def test_character_positions_reference_original_document(tokenizer):
    text = "# Heading\nSome policy text."

    chunks = make_chunks(text, tokenizer, filename="policy.md")

    for chunk in chunks:
        assert text[chunk.start_char : chunk.end_char] == chunk.text


def test_source_lineage_is_preserved(tokenizer):
    chunks = make_chunks("A short policy document.", tokenizer)
    chunk = chunks[0]

    assert chunk.source_id == "source-001"
    assert chunk.record_id == "record-001"
    assert chunk.original_filename == "notes.txt"
    assert len(chunk.content_sha256) == 64
    assert chunk.parser_version == "1.0"
    assert chunk.contract_version == "1.0"
    assert chunk.chunking_version == CHUNKING_VERSION


def test_chunk_ids_are_deterministic(tokenizer):
    first = make_chunks("Repeatable source text.", tokenizer)
    second = make_chunks("Repeatable source text.", tokenizer)

    assert [chunk.chunk_id for chunk in first] == [chunk.chunk_id for chunk in second]


def test_empty_text_returns_no_chunks(tokenizer):
    assert make_chunks("   \n  ", tokenizer) == []


def test_missing_offset_mapping_is_rejected():
    class InvalidTokenizer:
        def __call__(self, *args, **kwargs):
            return {"input_ids": [1, 2]}

    with pytest.raises(ValueError, match="offset mappings"):
        make_chunks("Some source text.", InvalidTokenizer())


def test_non_string_document_is_rejected(tokenizer):
    with pytest.raises(TypeError, match="string"):
        make_chunks(None, tokenizer)
