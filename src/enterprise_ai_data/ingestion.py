"""Local-first document ingestion with immutable Bronze storage and SQLite lineage."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

PARSER_VERSION = "1.0"
CONTRACT_VERSION = "1.0"
DEFAULT_MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024

SUPPORTED_FORMATS = {
    ".txt": ("text/plain",),
    ".md": ("text/markdown", "text/x-markdown"),
}

_SOURCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True)
class IngestionResult:
    """Outcome and provenance metadata for one ingestion attempt."""

    record_id: str
    source_id: str
    original_filename: str
    declared_media_type: str | None
    detected_media_type: str | None
    file_size_bytes: int
    content_sha256: str | None
    ingested_at_utc: str
    parser_version: str
    contract_version: str
    status: str
    error_category: str | None
    error_message: str | None
    bronze_path: str | None
    extracted_text: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a serializable representation of the result."""
        return asdict(self)


class DocumentIngestionService:
    """Validate, parse and persist local documents without external services."""

    def __init__(
        self,
        data_dir: Path | str,
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    ) -> None:
        if max_file_size_bytes <= 0:
            raise ValueError("Maximum file size must be positive")

        self.data_dir = Path(data_dir)
        self.bronze_dir = self.data_dir / "bronze"
        self.database_path = self.data_dir / "ingestion.sqlite3"
        self.max_file_size_bytes = max_file_size_bytes

        self.bronze_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS document_ingestions (
                    record_id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    declared_media_type TEXT,
                    detected_media_type TEXT,
                    file_size_bytes INTEGER NOT NULL,
                    content_sha256 TEXT,
                    ingested_at_utc TEXT NOT NULL,
                    parser_version TEXT NOT NULL,
                    contract_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_category TEXT,
                    error_message TEXT,
                    bronze_path TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ingestion_source_hash
                ON document_ingestions(source_id, content_sha256)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ingestion_content_hash
                ON document_ingestions(content_sha256)
                """
            )

    def _persist(self, result: IngestionResult) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO document_ingestions (
                    record_id, source_id, original_filename,
                    declared_media_type, detected_media_type,
                    file_size_bytes, content_sha256, ingested_at_utc,
                    parser_version, contract_version, status,
                    error_category, error_message, bronze_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    source_id = excluded.source_id,
                    original_filename = excluded.original_filename,
                    declared_media_type = excluded.declared_media_type,
                    detected_media_type = excluded.detected_media_type,
                    file_size_bytes = excluded.file_size_bytes,
                    content_sha256 = excluded.content_sha256,
                    ingested_at_utc = excluded.ingested_at_utc,
                    parser_version = excluded.parser_version,
                    contract_version = excluded.contract_version,
                    status = excluded.status,
                    error_category = excluded.error_category,
                    error_message = excluded.error_message,
                    bronze_path = excluded.bronze_path
                """,
                (
                    result.record_id,
                    result.source_id,
                    result.original_filename,
                    result.declared_media_type,
                    result.detected_media_type,
                    result.file_size_bytes,
                    result.content_sha256,
                    result.ingested_at_utc,
                    result.parser_version,
                    result.contract_version,
                    result.status,
                    result.error_category,
                    result.error_message,
                    result.bronze_path,
                ),
            )

    def _history(self, source_id: str) -> list[sqlite3.Row]:
        with self._connect() as connection:
            return list(
                connection.execute(
                    """
                    SELECT * FROM document_ingestions
                    WHERE source_id = ?
                      AND status IN ('accepted', 'duplicate', 'changed')
                    ORDER BY ingested_at_utc DESC
                    """,
                    (source_id,),
                )
            )

    def _find_content(self, content_hash: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                """
                SELECT * FROM document_ingestions
                WHERE content_sha256 = ?
                  AND status IN ('accepted', 'changed')
                ORDER BY ingested_at_utc ASC
                LIMIT 1
                """,
                (content_hash,),
            ).fetchone()

    def list_records(self, source_id: str | None = None) -> list[dict[str, object]]:
        """Return persisted ingestion metadata, optionally for one source."""
        with self._connect() as connection:
            if source_id is None:
                rows = connection.execute(
                    """
                    SELECT * FROM document_ingestions
                    ORDER BY ingested_at_utc, record_id
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM document_ingestions
                    WHERE source_id = ?
                    ORDER BY ingested_at_utc, record_id
                    """,
                    (source_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def ingest_bytes(
        self,
        *,
        source_id: str,
        filename: str,
        content: bytes,
        declared_media_type: str | None = None,
        record_id: str | None = None,
    ) -> IngestionResult:
        """Ingest bytes idempotently when a stable record ID is supplied."""
        if record_id is None:
            record_id = str(uuid.uuid4())
        elif not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("Record ID must be a non-empty string.")
        timestamp = datetime.now(UTC).isoformat()
        safe_source_id = source_id if isinstance(source_id, str) else ""
        safe_filename = filename if isinstance(filename, str) else ""
        declared = (
            declared_media_type.split(";", 1)[0].strip().lower()
            if isinstance(declared_media_type, str) and declared_media_type.strip()
            else None
        )
        size = len(content) if isinstance(content, bytes) else 0
        digest = hashlib.sha256(content).hexdigest() if isinstance(content, bytes) else None

        filename_for_parse = safe_filename.replace("\\", "/").rsplit("/", 1)[-1]
        suffix = PurePosixPath(filename_for_parse).suffix.lower()
        detected = None

        def finish(
            status: str,
            category: str | None = None,
            message: str | None = None,
            bronze_path: str | None = None,
            extracted_text: str | None = None,
        ) -> IngestionResult:
            result = IngestionResult(
                record_id=record_id,
                source_id=safe_source_id,
                original_filename=safe_filename,
                declared_media_type=declared,
                detected_media_type=detected,
                file_size_bytes=size,
                content_sha256=digest,
                ingested_at_utc=timestamp,
                parser_version=PARSER_VERSION,
                contract_version=CONTRACT_VERSION,
                status=status,
                error_category=category,
                error_message=message,
                bronze_path=bronze_path,
                extracted_text=extracted_text,
            )
            self._persist(result)
            return result

        if not _SOURCE_ID_PATTERN.fullmatch(safe_source_id):
            return finish("rejected", "INVALID_SOURCE_ID", "Source identifier is invalid.")

        if not safe_filename or not filename_for_parse:
            return finish("rejected", "INVALID_FILENAME", "A valid filename is required.")

        if declared_media_type is not None and not isinstance(declared_media_type, str):
            return finish("rejected", "INVALID_MEDIA_TYPE", "The declared media type is invalid.")

        if not isinstance(content, bytes):
            return finish("rejected", "INVALID_CONTENT", "Document content must be bytes.")

        if size == 0:
            return finish("rejected", "EMPTY_FILE", "The document is empty.")

        if size > self.max_file_size_bytes:
            return finish("rejected", "FILE_TOO_LARGE", "The document exceeds the size limit.")

        allowed_media_types = SUPPORTED_FORMATS.get(suffix)
        if allowed_media_types is None:
            return finish(
                "rejected", "UNSUPPORTED_FORMAT", "This document format is not supported."
            )

        detected = allowed_media_types[0]
        if declared is not None and declared not in allowed_media_types:
            return finish(
                "rejected",
                "MEDIA_TYPE_MISMATCH",
                "The declared media type does not match the supported file format.",
            )

        try:
            extracted = content.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            return finish("rejected", "INVALID_ENCODING", "The document must use valid UTF-8.")

        if "\x00" in extracted:
            return finish(
                "rejected", "MALFORMED_CONTENT", "The document contains invalid text data."
            )

        extracted = extracted.strip()
        if not extracted:
            return finish("rejected", "EMPTY_TEXT", "No usable text was extracted.")

        assert digest is not None

        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM document_ingestions WHERE record_id = ?",
                (record_id,),
            ).fetchone()

        if existing is not None:
            if (
                existing["source_id"] != safe_source_id
                or existing["original_filename"] != safe_filename
                or existing["declared_media_type"] != declared
                or existing["content_sha256"] != digest
            ):
                raise ValueError("Record ID already exists with different ingestion content.")

            if existing["status"] != "failed":
                return IngestionResult(
                    record_id=existing["record_id"],
                    source_id=existing["source_id"],
                    original_filename=existing["original_filename"],
                    declared_media_type=existing["declared_media_type"],
                    detected_media_type=existing["detected_media_type"],
                    file_size_bytes=existing["file_size_bytes"],
                    content_sha256=existing["content_sha256"],
                    ingested_at_utc=existing["ingested_at_utc"],
                    parser_version=existing["parser_version"],
                    contract_version=existing["contract_version"],
                    status=existing["status"],
                    error_category=existing["error_category"],
                    error_message=existing["error_message"],
                    bronze_path=existing["bronze_path"],
                    extracted_text=extracted,
                )

        history = self._history(source_id)

        if any(row["content_sha256"] == digest for row in history):
            existing = next(row for row in history if row["content_sha256"] == digest)
            return finish(
                "duplicate",
                bronze_path=existing["bronze_path"],
                extracted_text=extracted,
            )

        prior_source = bool(history)
        matching_content = self._find_content(digest)

        if prior_source:
            status = "changed"
        elif matching_content is not None:
            return finish(
                "duplicate",
                bronze_path=matching_content["bronze_path"],
                extracted_text=extracted,
            )
        else:
            status = "accepted"

        destination = self.bronze_dir / source_id / f"{digest}{suffix}"

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                temporary = destination.with_name(f".{digest}.{record_id}.tmp")
                try:
                    with temporary.open("xb") as output:
                        output.write(content)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary, destination)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            return finish(
                "failed",
                "STORAGE_ERROR",
                "The document could not be stored in local Bronze storage.",
            )

        return finish(
            status,
            bronze_path=str(destination),
            extracted_text=extracted,
        )
