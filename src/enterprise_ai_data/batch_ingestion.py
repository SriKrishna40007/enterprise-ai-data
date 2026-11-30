"""Resumable, local-first batch and incremental document ingestion."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from enterprise_ai_data.authorized_ingestion import AuthorizedIngestionService
from enterprise_ai_data.data_quality import DatasetSchema, FieldRule
from enterprise_ai_data.schema_evolution import SchemaRegistry

_DEFAULT_BATCH_SCHEMA_NAME = "document-batch"
_DEFAULT_BATCH_SCHEMA_VERSION = "1.0.0"
_DEFAULT_BATCH_SCHEMA = DatasetSchema(
    name=_DEFAULT_BATCH_SCHEMA_NAME,
    fields=(
        FieldRule("source_id", str),
        FieldRule("filename", str),
        FieldRule("content_sha256", str),
        FieldRule("declared_media_type", str, required=False, nullable=True),
    ),
    key_fields=("source_id",),
)

if TYPE_CHECKING:
    from enterprise_ai_data.indexing import DocumentIndexingService
    from enterprise_ai_data.monitoring import MonitoringService


@dataclass(frozen=True)
class BatchDocument:
    """One source document supplied to a batch."""

    source_id: str
    filename: str
    content: bytes
    declared_media_type: str | None = None


@dataclass(frozen=True)
class BatchIngestionResult:
    """Summary of a batch execution."""

    batch_id: str
    status: str
    processed: int
    unchanged: int
    rejected: int
    withdrawn: int
    pending: int


class BatchIngestionService:
    """Persist batch inputs, checkpoints, source versions and withdrawals.

    A batch ID is immutable: resuming it requires the exact same manifest.
    Payloads are retained locally in SQLite so interrupted batches can resume
    without requiring the original in-memory input objects.
    """

    def __init__(
        self,
        authorized_ingestion: AuthorizedIngestionService,
        indexing: DocumentIndexingService,
        checkpoint_path: str | Path,
        schema_registry: SchemaRegistry | None = None,
        monitoring: MonitoringService | None = None,
    ) -> None:
        if authorized_ingestion.ingestion is not indexing.ingestion:
            raise ValueError("Ingestion and indexing must use the same ingestion service.")

        self.authorized_ingestion = authorized_ingestion
        self.authorization = authorized_ingestion.authorization
        self.indexing = indexing
        self.checkpoint_path = Path(checkpoint_path)
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        self.schema_registry = schema_registry or SchemaRegistry(self.checkpoint_path)
        self.monitoring = monitoring
        self.schema_registry.register(
            _DEFAULT_BATCH_SCHEMA,
            _DEFAULT_BATCH_SCHEMA_VERSION,
        )
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.checkpoint_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS ingestion_batches (
                    batch_id TEXT PRIMARY KEY,
                    source_group TEXT NOT NULL,
                    manifest_sha256 TEXT NOT NULL,
                    manifest_version INTEGER NOT NULL DEFAULT 2,
                    schema_name TEXT NOT NULL DEFAULT 'document-batch',
                    schema_version TEXT NOT NULL DEFAULT '1.0.0',
                    complete_snapshot INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS ingestion_batch_items (
                    batch_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    content BLOB NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    declared_media_type TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    record_id TEXT,
                    error TEXT,
                    PRIMARY KEY (batch_id, source_id),
                    FOREIGN KEY (batch_id)
                        REFERENCES ingestion_batches(batch_id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS ingestion_source_state (
                    source_group TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    last_batch_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (source_group, source_id)
                );

                CREATE INDEX IF NOT EXISTS idx_batch_items_status
                    ON ingestion_batch_items(batch_id, status);

                CREATE INDEX IF NOT EXISTS idx_source_state_active
                    ON ingestion_source_state(source_group, active);
                """
            )

            # Additive migration for databases created before B23.
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(ingestion_batches)").fetchall()
            }
            migrations = {
                "manifest_version": ("INTEGER NOT NULL DEFAULT 1"),
                "schema_name": ("TEXT NOT NULL DEFAULT 'document-batch'"),
                "schema_version": ("TEXT NOT NULL DEFAULT '1.0.0'"),
            }
            for column, definition in migrations.items():
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE ingestion_batches ADD COLUMN {column} {definition}"
                    )

    @staticmethod
    def _validate_documents(
        documents: Iterable[BatchDocument],
    ) -> list[BatchDocument]:
        items = list(documents)
        seen: set[str] = set()

        for item in items:
            if not isinstance(item, BatchDocument):
                raise TypeError("Every batch item must be a BatchDocument.")
            if not isinstance(item.source_id, str) or not item.source_id.strip():
                raise ValueError("Every batch source ID must be non-empty.")
            if item.source_id in seen:
                raise ValueError(f"Duplicate source ID in batch: {item.source_id}")
            if not isinstance(item.filename, str) or not item.filename.strip():
                raise ValueError("Every batch filename must be non-empty.")
            if not isinstance(item.content, bytes):
                raise TypeError("Batch document content must be bytes.")
            if item.declared_media_type is not None and not isinstance(
                item.declared_media_type, str
            ):
                raise TypeError("Declared media type must be a string or None.")
            seen.add(item.source_id)

        return items

    @staticmethod
    def _digest(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    @classmethod
    def _manifest_digest(
        cls,
        documents: list[BatchDocument],
        schema_name: str | None = None,
        schema_version: str | None = None,
    ) -> str:
        manifest = [
            {
                "source_id": item.source_id,
                "filename": item.filename,
                "content_sha256": cls._digest(item.content),
                "declared_media_type": item.declared_media_type,
            }
            for item in sorted(documents, key=lambda value: value.source_id)
        ]
        if schema_name is None and schema_version is None:
            payload = manifest
        else:
            if not schema_name or not schema_version:
                raise ValueError("Schema name and version must be supplied together.")
            payload = {
                "documents": manifest,
                "schema_name": schema_name,
                "schema_version": schema_version,
            }

        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return cls._digest(encoded)

    def _prepare_batch(
        self,
        batch_id: str,
        source_group: str,
        documents: list[BatchDocument],
        complete_snapshot: bool,
        schema_name: str,
        schema_version: str,
    ) -> None:
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise ValueError("Batch ID must be non-empty.")
        if not isinstance(source_group, str) or not source_group.strip():
            raise ValueError("Source group must be non-empty.")

        manifest_digest = self._manifest_digest(
            documents,
            schema_name,
            schema_version,
        )

        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM ingestion_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()

            if existing is not None:
                legacy_match = (
                    existing["manifest_version"] == 1
                    and schema_name == _DEFAULT_BATCH_SCHEMA_NAME
                    and schema_version == _DEFAULT_BATCH_SCHEMA_VERSION
                    and existing["manifest_sha256"] == self._manifest_digest(documents)
                )
                current_match = (
                    existing["manifest_version"] == 2
                    and existing["manifest_sha256"] == manifest_digest
                    and existing["schema_name"] == schema_name
                    and existing["schema_version"] == schema_version
                )

                if (
                    existing["source_group"] != source_group
                    or bool(existing["complete_snapshot"]) != complete_snapshot
                    or not (legacy_match or current_match)
                ):
                    raise ValueError(
                        "Batch ID already exists with a different manifest or scope "
                        "(including schema)."
                    )

                if legacy_match:
                    connection.execute(
                        """
                        UPDATE ingestion_batches
                        SET manifest_sha256 = ?, manifest_version = 2,
                            schema_name = ?, schema_version = ?
                        WHERE batch_id = ?
                        """,
                        (manifest_digest, schema_name, schema_version, batch_id),
                    )
                return

            connection.execute(
                """
                INSERT INTO ingestion_batches (
                    batch_id, source_group, manifest_sha256,
                    manifest_version, schema_name, schema_version,
                    complete_snapshot, status
                ) VALUES (?, ?, ?, 2, ?, ?, ?, 'running')
                """,
                (
                    batch_id,
                    source_group,
                    manifest_digest,
                    schema_name,
                    schema_version,
                    int(complete_snapshot),
                ),
            )

            connection.executemany(
                """
                INSERT INTO ingestion_batch_items (
                    batch_id, source_id, filename, content,
                    content_sha256, declared_media_type
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        batch_id,
                        item.source_id,
                        item.filename,
                        sqlite3.Binary(item.content),
                        self._digest(item.content),
                        item.declared_media_type,
                    )
                    for item in documents
                ],
            )

    def _process_items(self, batch_id: str, credential: str) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT i.*, b.source_group
                FROM ingestion_batch_items AS i
                JOIN ingestion_batches AS b USING (batch_id)
                WHERE i.batch_id = ?
                  AND i.status IN ('pending', 'failed')
                ORDER BY i.source_id
                """,
                (batch_id,),
            ).fetchall()

        for row in rows:
            source_id = row["source_id"]
            digest = row["content_sha256"]

            with self._connect() as connection:
                current = connection.execute(
                    """
                    SELECT content_sha256, version
                    FROM ingestion_source_state
                    WHERE source_group = ? AND source_id = ? AND active = 1
                    """,
                    (row["source_group"], source_id),
                ).fetchone()

            if current is not None and current["content_sha256"] == digest:
                principal = self.authorization.authenticate(credential)
                registered = self.authorization.ensure_ingestion_allowed(principal, source_id)
                if not registered:
                    raise PermissionError(
                        f"Cannot mark an unowned source as unchanged: {source_id}"
                    )

                with self._connect() as connection:
                    connection.execute(
                        """
                        UPDATE ingestion_source_state
                        SET last_batch_id = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE source_group = ? AND source_id = ?
                        """,
                        (batch_id, row["source_group"], source_id),
                    )
                    connection.execute(
                        """
                        UPDATE ingestion_batch_items
                        SET status = 'unchanged', error = NULL
                        WHERE batch_id = ? AND source_id = ?
                        """,
                        (batch_id, source_id),
                    )
                continue

            try:
                if row["record_id"] is not None:
                    principal = self.authorization.authenticate(credential)
                    registered = self.authorization.ensure_ingestion_allowed(principal, source_id)
                    if not registered:
                        raise PermissionError(
                            f"Cannot resume an ingestion without verified ownership: {source_id}"
                        )

                    result = next(
                        (
                            record
                            for record in self.authorized_ingestion.ingestion.list_records(
                                source_id
                            )
                            if record["record_id"] == row["record_id"]
                        ),
                        None,
                    )
                    if result is None:
                        raise RuntimeError(
                            f"Persisted ingestion record is missing: {row['record_id']}"
                        )

                    result_status = result["status"]
                    result_record_id = result["record_id"]
                    result_error = result["error_message"]
                else:
                    result = self.authorized_ingestion.ingest_bytes(
                        credential=credential,
                        source_id=source_id,
                        filename=row["filename"],
                        content=bytes(row["content"]),
                        declared_media_type=row["declared_media_type"],
                        record_id=str(
                            uuid.uuid5(
                                uuid.NAMESPACE_URL,
                                f"enterprise-ai-data:{batch_id}:{source_id}",
                            )
                        ),
                    )
                    result_status = result.status
                    result_record_id = result.record_id
                    result_error = result.error_message

                    # Persist the record identity before indexing so an indexing
                    # interruption can resume without ingesting the payload again.
                    with self._connect() as connection:
                        connection.execute(
                            """
                            UPDATE ingestion_batch_items
                            SET record_id = ?
                            WHERE batch_id = ? AND source_id = ?
                            """,
                            (result_record_id, batch_id, source_id),
                        )

                if result_status in {"accepted", "changed", "duplicate"}:
                    indexed = self.indexing.index_record(result)
                    if indexed.status != "indexed":
                        raise RuntimeError(f"Indexing did not complete for source {source_id}.")
                elif result_status in {"rejected", "failed"}:
                    with self._connect() as connection:
                        connection.execute(
                            """
                            UPDATE ingestion_batch_items
                            SET status = ?, record_id = ?, error = ?
                            WHERE batch_id = ? AND source_id = ?
                            """,
                            (
                                result_status,
                                result_record_id,
                                result_error,
                                batch_id,
                                source_id,
                            ),
                        )
                    continue
                else:
                    raise RuntimeError(f"Unexpected ingestion status: {result_status}")

                next_version = (current["version"] + 1) if current else 1

                with self._connect() as connection:
                    connection.execute(
                        """
                        INSERT INTO ingestion_source_state (
                            source_group, source_id, content_sha256,
                            version, active, last_batch_id
                        ) VALUES (?, ?, ?, ?, 1, ?)
                        ON CONFLICT(source_group, source_id) DO UPDATE SET
                            content_sha256 = excluded.content_sha256,
                            version = excluded.version,
                            active = 1,
                            last_batch_id = excluded.last_batch_id,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (
                            row["source_group"],
                            source_id,
                            digest,
                            next_version,
                            batch_id,
                        ),
                    )
                    connection.execute(
                        """
                        UPDATE ingestion_batch_items
                        SET status = 'processed', record_id = ?, error = NULL
                        WHERE batch_id = ? AND source_id = ?
                        """,
                        (result_record_id, batch_id, source_id),
                    )

            except Exception as exc:
                with self._connect() as connection:
                    connection.execute(
                        """
                        UPDATE ingestion_batch_items
                        SET status = 'failed', error = ?
                        WHERE batch_id = ? AND source_id = ?
                        """,
                        (str(exc)[:1000], batch_id, source_id),
                    )
                raise

    def _withdraw_missing_sources(self, batch_id: str, credential: str) -> int:
        with self._connect() as connection:
            batch = connection.execute(
                "SELECT source_group FROM ingestion_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            included = {
                row["source_id"]
                for row in connection.execute(
                    """
                    SELECT source_id FROM ingestion_batch_items
                    WHERE batch_id = ?
                    """,
                    (batch_id,),
                ).fetchall()
            }
            active = connection.execute(
                """
                SELECT source_id FROM ingestion_source_state
                WHERE source_group = ? AND active = 1
                """,
                (batch["source_group"],),
            ).fetchall()

        principal = self.authorization.authenticate(credential)
        candidates = [row["source_id"] for row in active if row["source_id"] not in included]

        # Preflight every candidate before performing any destructive action.
        for source_id in candidates:
            registered = self.authorization.ensure_ingestion_allowed(principal, source_id)
            if not registered:
                raise PermissionError(
                    f"Cannot withdraw a source without verified ownership: {source_id}"
                )

        withdrawn = 0
        for source_id in candidates:
            self.indexing.delete_source(source_id)

            with self._connect() as connection:
                connection.execute(
                    """
                    UPDATE ingestion_source_state
                    SET active = 0, updated_at = CURRENT_TIMESTAMP,
                        last_batch_id = ?
                    WHERE source_group = ? AND source_id = ?
                    """,
                    (batch_id, batch["source_group"], source_id),
                )
            withdrawn += 1

        return withdrawn

    def run_batch(
        self,
        *,
        batch_id: str,
        source_group: str,
        credential: str,
        documents: Iterable[BatchDocument],
        complete_snapshot: bool = False,
        schema_name: str = _DEFAULT_BATCH_SCHEMA_NAME,
        schema_version: str = _DEFAULT_BATCH_SCHEMA_VERSION,
    ) -> BatchIngestionResult:
        """Run or resume a batch and record privacy-safe operational evidence."""
        if self.monitoring is None:
            return self._run_batch_impl(
                batch_id=batch_id,
                source_group=source_group,
                credential=credential,
                documents=documents,
                complete_snapshot=complete_snapshot,
                schema_name=schema_name,
                schema_version=schema_version,
            )

        started = time.perf_counter()
        try:
            result = self._run_batch_impl(
                batch_id=batch_id,
                source_group=source_group,
                credential=credential,
                documents=documents,
                complete_snapshot=complete_snapshot,
                schema_name=schema_name,
                schema_version=schema_version,
            )
        except Exception as exc:
            try:
                self.monitoring.record_event(
                    component="ingestion",
                    operation="batch",
                    status="failure",
                    duration_ms=(time.perf_counter() - started) * 1000,
                    metadata={"error_type": type(exc).__name__},
                )
            except Exception:
                pass
            raise

        try:
            self.monitoring.record_batch_result(
                result,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        except Exception:
            pass
        return result

    def _run_batch_impl(
        self,
        *,
        batch_id: str,
        source_group: str,
        credential: str,
        documents: Iterable[BatchDocument],
        complete_snapshot: bool = False,
        schema_name: str = _DEFAULT_BATCH_SCHEMA_NAME,
        schema_version: str = _DEFAULT_BATCH_SCHEMA_VERSION,
    ) -> BatchIngestionResult:
        """Create or resume a batch using the exact original manifest.

        Withdrawals are inferred only when complete_snapshot=True. An empty
        complete snapshot is therefore an explicit request to withdraw all
        active sources in that source group.
        """
        items = self._validate_documents(documents)
        self.schema_registry.get(schema_name, schema_version)
        self._prepare_batch(
            batch_id,
            source_group,
            items,
            complete_snapshot,
            schema_name,
            schema_version,
        )

        with self._connect() as connection:
            batch = connection.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()

        if batch["status"] != "completed":
            self._process_items(batch_id, credential)

            with self._connect() as connection:
                failed = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM ingestion_batch_items
                    WHERE batch_id = ? AND status IN ('pending', 'failed')
                    """,
                    (batch_id,),
                ).fetchone()["total"]

                rejected = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM ingestion_batch_items
                    WHERE batch_id = ? AND status = 'rejected'
                    """,
                    (batch_id,),
                ).fetchone()["total"]

            if failed:
                raise RuntimeError("Batch has failed or pending items; resume it to retry.")

            if rejected:
                with self._connect() as connection:
                    connection.execute(
                        """
                        UPDATE ingestion_batches SET status = 'partial'
                        WHERE batch_id = ?
                        """,
                        (batch_id,),
                    )
            else:
                if complete_snapshot:
                    self._withdraw_missing_sources(batch_id, credential)

                with self._connect() as connection:
                    connection.execute(
                        """
                        UPDATE ingestion_batches
                        SET status = 'completed', completed_at = CURRENT_TIMESTAMP
                        WHERE batch_id = ?
                        """,
                        (batch_id,),
                    )

        return self.get_batch_result(batch_id)

    def get_batch_result(self, batch_id: str) -> BatchIngestionResult:
        """Return persisted batch counts without changing batch state."""
        with self._connect() as connection:
            batch = connection.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if batch is None:
                raise KeyError(f"Unknown batch: {batch_id}")

            counts = {
                row["status"]: row["total"]
                for row in connection.execute(
                    """
                    SELECT status, COUNT(*) AS total
                    FROM ingestion_batch_items
                    WHERE batch_id = ?
                    GROUP BY status
                    """,
                    (batch_id,),
                ).fetchall()
            }

            withdrawn = connection.execute(
                """
                SELECT COUNT(*) AS total
                FROM ingestion_source_state
                WHERE last_batch_id = ? AND active = 0
                """,
                (batch_id,),
            ).fetchone()["total"]

        return BatchIngestionResult(
            batch_id=batch_id,
            status=batch["status"],
            processed=counts.get("processed", 0),
            unchanged=counts.get("unchanged", 0),
            rejected=counts.get("rejected", 0),
            withdrawn=withdrawn,
            pending=counts.get("pending", 0) + counts.get("failed", 0),
        )
