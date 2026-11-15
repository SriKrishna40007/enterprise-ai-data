"""Token-aware document chunking with source and section lineage."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

CHUNKING_VERSION = "1.0"

_MARKDOWN_HEADING = re.compile(r"(?m)^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")


@dataclass(frozen=True)
class ChunkingConfig:
    """Validated token-based chunking configuration."""

    target_chunk_tokens: int = 220
    overlap_tokens: int = 40
    min_chunk_tokens: int = 20
    max_sequence_length: int = 256
    special_token_reserve: int = 2

    def __post_init__(self) -> None:
        if self.target_chunk_tokens <= 0:
            raise ValueError("Target chunk size must be positive.")
        if self.overlap_tokens < 0:
            raise ValueError("Chunk overlap cannot be negative.")
        if self.overlap_tokens >= self.target_chunk_tokens:
            raise ValueError("Chunk overlap must be smaller than target size.")
        if not 0 < self.min_chunk_tokens <= self.target_chunk_tokens:
            raise ValueError("Minimum chunk size must be positive and no larger than target.")
        if self.special_token_reserve < 0:
            raise ValueError("Special token reserve cannot be negative.")
        if self.max_sequence_length <= self.special_token_reserve:
            raise ValueError("Maximum sequence length is too small.")
        if self.target_chunk_tokens + self.special_token_reserve > self.max_sequence_length:
            raise ValueError("Target chunk size exceeds the model sequence limit.")


@dataclass(frozen=True)
class DocumentChunk:
    """A text chunk with original document provenance."""

    chunk_id: str
    source_id: str
    record_id: str
    content_sha256: str
    original_filename: str
    parser_version: str
    contract_version: str
    chunking_version: str
    chunk_index: int
    token_start: int
    token_end: int
    start_char: int
    end_char: int
    section_heading: str | None
    text: str


@dataclass(frozen=True)
class _Section:
    text: str
    start_char: int
    heading: str | None


def _split_sections(text: str, markdown: bool) -> list[_Section]:
    """Split Markdown at headings while retaining original character positions."""
    if not markdown:
        return [_Section(text=text, start_char=0, heading=None)]

    matches = list(_MARKDOWN_HEADING.finditer(text))
    if not matches:
        return [_Section(text=text, start_char=0, heading=None)]

    sections: list[_Section] = []

    if matches[0].start() > 0:
        sections.append(
            _Section(
                text=text[: matches[0].start()],
                start_char=0,
                heading=None,
            )
        )

    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append(
            _Section(
                text=text[match.start() : end],
                start_char=match.start(),
                heading=match.group(2).strip(),
            )
        )

    return sections


def _get_offsets(tokenizer: object, text: str) -> list[tuple[int, int]]:
    """Obtain exact character offsets from a compatible fast tokenizer."""
    try:
        encoded = tokenizer(
            text,
            add_special_tokens=False,
            return_offsets_mapping=True,
            truncation=False,
        )
    except (TypeError, NotImplementedError) as exc:
        raise ValueError("A fast tokenizer supporting offset mappings is required.") from exc

    offsets = encoded.get("offset_mapping")
    if offsets is None:
        raise ValueError("Tokenizer did not return character offset mappings.")

    validated: list[tuple[int, int]] = []

    for pair in offsets:
        if len(pair) != 2:
            raise ValueError("Tokenizer returned an invalid offset pair.")

        start, end = int(pair[0]), int(pair[1])

        if not 0 <= start < end <= len(text):
            raise ValueError("Tokenizer returned an out-of-range character offset.")

        validated.append((start, end))

    return validated


def _windows(token_count: int, config: ChunkingConfig) -> list[tuple[int, int]]:
    """Create overlapping token windows without dropping the final tokens."""
    if token_count == 0:
        return []

    result: list[tuple[int, int]] = []
    start = 0

    while start < token_count:
        end = min(start + config.target_chunk_tokens, token_count)
        result.append((start, end))

        if end == token_count:
            break

        start = end - config.overlap_tokens

    if len(result) > 1 and result[-1][1] - result[-1][0] < config.min_chunk_tokens:
        previous_start, _ = result[-2]
        result[-2] = (previous_start, result[-1][1])
        result.pop()

    return result


def chunk_document(
    *,
    text: str,
    source_id: str,
    record_id: str,
    content_sha256: str,
    original_filename: str,
    parser_version: str,
    contract_version: str,
    tokenizer: object,
    config: ChunkingConfig | None = None,
) -> list[DocumentChunk]:
    """Chunk one accepted document while preserving provenance and positions.

    Markdown documents are segmented by heading. TXT documents are treated
    as one section. Token positions are relative to their section; character
    positions are absolute offsets in the original extracted document.
    """
    if not isinstance(text, str):
        raise TypeError("Document text must be a string.")

    required = {
        "source_id": source_id,
        "record_id": record_id,
        "content_sha256": content_sha256,
        "original_filename": original_filename,
        "parser_version": parser_version,
        "contract_version": contract_version,
    }

    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string.")

    if not text.strip():
        return []

    settings = config or ChunkingConfig()
    markdown = original_filename.lower().endswith(".md")
    sections = _split_sections(text, markdown)

    chunks: list[DocumentChunk] = []

    for section in sections:
        if not section.text.strip():
            continue

        offsets = _get_offsets(tokenizer, section.text)

        for token_start, token_end in _windows(len(offsets), settings):
            local_start = offsets[token_start][0]
            local_end = offsets[token_end - 1][1]

            absolute_start = section.start_char + local_start
            absolute_end = section.start_char + local_end
            chunk_text = text[absolute_start:absolute_end]

            chunk_index = len(chunks)

            identity = "\0".join(
                (
                    source_id,
                    content_sha256,
                    CHUNKING_VERSION,
                    str(settings.target_chunk_tokens),
                    str(settings.overlap_tokens),
                    str(settings.min_chunk_tokens),
                    str(chunk_index),
                    str(absolute_start),
                    str(absolute_end),
                )
            )
            chunk_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()

            chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id,
                    source_id=source_id,
                    record_id=record_id,
                    content_sha256=content_sha256,
                    original_filename=original_filename,
                    parser_version=parser_version,
                    contract_version=contract_version,
                    chunking_version=CHUNKING_VERSION,
                    chunk_index=chunk_index,
                    token_start=token_start,
                    token_end=token_end,
                    start_char=absolute_start,
                    end_char=absolute_end,
                    section_heading=section.heading,
                    text=chunk_text,
                )
            )

    return chunks
