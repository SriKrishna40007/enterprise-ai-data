# B05 — Document Ingestion and Processing Contract

## Purpose

Define a local-first, deterministic ingestion boundary for untrusted documents.
Ingestion does not invoke a model, embedding service or external endpoint.

## Ingestion responsibilities

1. Accept a local document and its source metadata.
2. Validate the file before parsing.
3. Identify the supported format using an explicit allowlist.
4. Extract text through a format-specific parser.
5. Calculate a SHA-256 content hash.
6. Retain a stable source identifier and processing metadata.
7. Detect unchanged duplicates and changed content.
8. Record a processing outcome without exposing document contents in logs.

## Initial format policy

The implementation must declare its supported extensions and media types
in one authoritative allowlist. A file extension alone is not proof that
the content is valid for that format.

Unsupported formats must be rejected explicitly. Parser availability must
not silently expand the supported-format contract.

## Validation requirements

Reject:
- Empty files and files that extract no usable text.
- Files exceeding the configured maximum size.
- Unsupported extensions or media types.
- Malformed or invalidly encoded content.
- Content that fails format-specific parsing.

Validation failures must return a stable error category and a safe message.
Raw document contents and sensitive parser internals must not be logged.

## Source identity and metadata

Each ingestion record must preserve:
- Stable source identifier.
- Original filename as untrusted metadata.
- Declared and detected media type.
- File size in bytes.
- SHA-256 content hash.
- Ingestion timestamp in UTC.
- Parser and contract version.
- Processing status and safe error category, if applicable.

Metadata must not be used as a filesystem path without validation.

## Duplicate and changed-document behaviour

- Same source identifier and same content hash: classify as unchanged duplicate.
- Same source identifier and different content hash: classify as changed content.
- Different source identifier and same content hash: classify as duplicate content
  while preserving the distinct source identity.
- Failed processing must not be recorded as successful ingestion.

The implementation must define how a changed document relates to its prior
version and must not silently overwrite the original source.

## Storage and trust boundaries

Original accepted content belongs in the local Bronze layer.
No remote upload, model inference or embedding operation is part of B05.
Uploaded content is untrusted data, including content from authenticated users.

## Processing statuses

The implementation must distinguish at least:
- accepted
- duplicate
- changed
- rejected
- failed

Status transitions and processing errors must be testable and traceable.

## Acceptance mapping

- B05.1: Supported document types and ingestion contracts are defined.
- B05.2: Parsing and text extraction are implemented.
- B05.3: Source identifiers and metadata are captured.
- B05.4: Empty, malformed and unsupported documents are validated.
- B05.5: Duplicate and changed documents are handled.
- B05.6: Processing status and safe errors are retained.

## Version 1.0 implementation profile

The initial implementation has the following explicit limits and behaviours:

- Supported extensions: `.txt` and `.md`.
- Supported declared media types: `text/plain`, `text/markdown`,
  and `text/x-markdown` for Markdown.
- Maximum document size: 5 MiB by default; configurable when the service
  is initialized.
- Text decoding: strict UTF-8, with an optional UTF-8 BOM.
- Null bytes, invalid UTF-8, empty files and whitespace-only extracted text
  are rejected.
- Detected media type is assigned from the supported extension allowlist;
  it is not a binary magic-byte identification mechanism.
- Extracted text is trimmed for the returned processing result. The original
  accepted bytes are retained in Bronze storage.

### Local persistence layout

- Ingestion metadata database: `data/ingestion.sqlite3` under the configured
  data directory.
- Bronze content: `data/bronze/<source_id>/<sha256><extension>`.
- Source identifiers are restricted to 1–128 characters matching
  letters, digits, dots, underscores and hyphens, beginning with a letter
  or digit.
- Content is written through a temporary file, flushed and synced, then
  atomically moved into its digest-based destination.
- Existing content is not overwritten when the destination already exists.
- SQLite connections are closed after each database operation.

### Status behaviour

- `accepted`: first successful ingestion for a source and content.
- `duplicate`: the content already exists for that source or another source.
- `changed`: a source with prior successful or duplicate history supplies
  new content; previous Bronze versions are retained.
- `rejected`: input validation or text parsing fails.
- `failed`: local Bronze storage fails; a safe failure record is persisted
  when the metadata database remains available.

The implementation is a local text-ingestion boundary. PDF, Office documents,
OCR, chunking, embeddings, model inference and remote storage are outside
this version's supported scope.

