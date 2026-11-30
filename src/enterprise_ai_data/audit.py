"""Privacy-conscious, append-only and tamper-evident audit event storage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from enterprise_ai_data.data_protection import redact_sensitive_data


class AuditError(Exception):
    """Base exception for audit operations."""


class AuditIntegrityError(AuditError):
    """Raised when the stored audit hash chain is invalid."""


@dataclass(frozen=True)
class AuditEvent:
    """A persisted audit event without sensitive source content."""

    event_id: str
    request_id: str
    timestamp: str
    event_type: str
    principal_id: str | None
    authorization_decision: str | None
    metadata: dict[str, Any]
    previous_hash: str
    event_hash: str


class AuditService:
    """Persist redacted audit events in a locally stored hash chain."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    request_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    principal_id TEXT,
                    authorization_decision TEXT,
                    metadata_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_audit_request
                ON audit_events(request_id, sequence)
                """
            )

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    @classmethod
    def _calculate_hash(cls, payload: dict[str, Any]) -> str:
        return hashlib.sha256(cls._canonical_json(payload).encode("utf-8")).hexdigest()

    @staticmethod
    def _event_payload(
        *,
        event_id: str,
        request_id: str,
        timestamp: str,
        event_type: str,
        principal_id: str | None,
        authorization_decision: str | None,
        metadata_json: str,
        previous_hash: str,
    ) -> dict[str, Any]:
        return {
            "event_id": event_id,
            "request_id": request_id,
            "timestamp": timestamp,
            "event_type": event_type,
            "principal_id": principal_id,
            "authorization_decision": authorization_decision,
            "metadata_json": metadata_json,
            "previous_hash": previous_hash,
        }

    def append(
        self,
        *,
        request_id: str,
        event_type: str,
        principal_id: str | None = None,
        authorization_decision: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        """Append a redacted event and link it to the previous event hash."""
        for value, label in (
            (request_id, "request_id"),
            (event_type, "event_type"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{label} must be a non-empty string")

        if principal_id is not None and (
            not isinstance(principal_id, str) or not principal_id.strip()
        ):
            raise ValueError("principal_id must be a non-empty string or None")

        if authorization_decision is not None and (
            not isinstance(authorization_decision, str) or not authorization_decision.strip()
        ):
            raise ValueError("authorization_decision must be a non-empty string or None")

        if metadata is not None and not isinstance(metadata, Mapping):
            raise ValueError("metadata must be a mapping or None")

        safe_metadata = redact_sensitive_data(dict(metadata or {}))
        metadata_json = self._canonical_json(safe_metadata)
        event_id = str(uuid.uuid4())
        timestamp = datetime.now(UTC).isoformat()

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                """
                SELECT event_hash FROM audit_events
                ORDER BY sequence DESC LIMIT 1
                """
            ).fetchone()
            previous_hash = previous["event_hash"] if previous else "GENESIS"

            payload = self._event_payload(
                event_id=event_id,
                request_id=request_id,
                timestamp=timestamp,
                event_type=event_type,
                principal_id=principal_id,
                authorization_decision=authorization_decision,
                metadata_json=metadata_json,
                previous_hash=previous_hash,
            )
            event_hash = self._calculate_hash(payload)

            connection.execute(
                """
                INSERT INTO audit_events (
                    event_id, request_id, timestamp, event_type,
                    principal_id, authorization_decision, metadata_json,
                    previous_hash, event_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    request_id,
                    timestamp,
                    event_type,
                    principal_id,
                    authorization_decision,
                    metadata_json,
                    previous_hash,
                    event_hash,
                ),
            )

        return AuditEvent(
            event_id=event_id,
            request_id=request_id,
            timestamp=timestamp,
            event_type=event_type,
            principal_id=principal_id,
            authorization_decision=authorization_decision,
            metadata=safe_metadata,
            previous_hash=previous_hash,
            event_hash=event_hash,
        )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> AuditEvent:
        return AuditEvent(
            event_id=row["event_id"],
            request_id=row["request_id"],
            timestamp=row["timestamp"],
            event_type=row["event_type"],
            principal_id=row["principal_id"],
            authorization_decision=row["authorization_decision"],
            metadata=json.loads(row["metadata_json"]),
            previous_hash=row["previous_hash"],
            event_hash=row["event_hash"],
        )

    def count_events(self) -> int:
        """Return the total number of persisted audit events."""
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS total FROM audit_events").fetchone()
        return int(row["total"])

    def list_events(self, *, limit: int = 100, offset: int = 0) -> list[AuditEvent]:
        """Return a bounded page of events, newest first."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer between 1 and 200")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM audit_events
                ORDER BY sequence DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_for_request(self, request_id: str) -> list[AuditEvent]:
        """Reconstruct the ordered event sequence for one request."""
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string")

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM audit_events
                WHERE request_id = ?
                ORDER BY sequence
                """,
                (request_id,),
            ).fetchall()

        return [self._from_row(row) for row in rows]

    def verify_chain(self) -> bool:
        """Verify every event hash and its link to the preceding event."""
        expected_previous = "GENESIS"

        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM audit_events ORDER BY sequence").fetchall()

        for row in rows:
            if row["previous_hash"] != expected_previous:
                raise AuditIntegrityError(
                    f"Audit chain link mismatch at sequence {row['sequence']}"
                )

            payload = self._event_payload(
                event_id=row["event_id"],
                request_id=row["request_id"],
                timestamp=row["timestamp"],
                event_type=row["event_type"],
                principal_id=row["principal_id"],
                authorization_decision=row["authorization_decision"],
                metadata_json=row["metadata_json"],
                previous_hash=row["previous_hash"],
            )
            calculated = self._calculate_hash(payload)

            if calculated != row["event_hash"]:
                raise AuditIntegrityError(
                    f"Audit event hash mismatch at sequence {row['sequence']}"
                )

            expected_previous = row["event_hash"]

        return True


def workflow_audit_callback(
    service: AuditService,
    request_id: str,
):
    """Bind secure workflow events to a request-correlated audit stream.

    The callback persists only the principal ID and privacy-safe event metadata.
    Tool arguments and results are deliberately not accepted as separate fields.
    """
    if not isinstance(service, AuditService):
        raise ValueError("service must be an AuditService")
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("request_id must be a non-empty string")

    def record(event_type: str, metadata: Mapping[str, Any]) -> None:
        if not isinstance(metadata, Mapping):
            raise ValueError("workflow audit metadata must be a mapping")
        safe_metadata = dict(metadata)
        principal_id = safe_metadata.pop("principal_id", None)
        service.append(
            request_id=request_id,
            event_type=event_type,
            principal_id=principal_id,
            metadata=safe_metadata,
        )

    return record
