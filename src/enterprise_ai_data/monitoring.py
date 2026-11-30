"""Privacy-safe local operational monitoring and recovery evidence."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SAFE_METRICS = {
    "status_code",
    "processed",
    "unchanged",
    "rejected",
    "withdrawn",
    "pending",
    "records_in",
    "records_out",
    "duplicate_count",
    "failed_count",
    "attempt",
    "precision_at_k",
    "recall_at_k",
    "mrr",
    "ndcg",
    "quality_score",
}

_SAFE_EVALUATION_METRICS = {
    "precision_at_k",
    "recall_at_k",
    "mean_reciprocal_rank",
    "ndcg_at_k",
    "citation_precision",
    "citation_coverage",
    "citation_link_validity",
    "evidence_quote_match_rate",
    "abstention_accuracy",
    "false_abstention_rate",
    "missed_abstention_rate",
    "unsupported_answer_rate",
    "tool_selection_accuracy",
    "task_completion_accuracy",
    "task_success_rate",
    "authorization_decision_accuracy",
    "approval_enforcement_accuracy",
    "unauthorized_execution_rate",
    "approval_bypass_rate",
}

_SAFE_EVALUATION_FIELDS = {
    f"metric_{name}_{stat}" for name in _SAFE_EVALUATION_METRICS for stat in ("mean", "count")
}

_SAFE_STRING_METADATA = {"error_type"}


def _safe_path(path: str) -> str:
    """Avoid retaining dynamic identifiers embedded in URL paths."""
    parts = []
    for part in path.split("/"):
        if not part:
            continue
        if re.fullmatch(r"[0-9a-fA-F-]{16,}", part) or part.isdigit():
            parts.append(":id")
        else:
            parts.append(part[:80])
    return "/" + "/".join(parts)


def _safe_metadata(metadata: dict[str, Any] | None) -> dict[str, int | float | bool | str]:
    """Persist only explicitly approved, non-content operational measurements."""
    safe: dict[str, int | float | bool | str] = {}
    for key, value in (metadata or {}).items():
        if key in _SAFE_STRING_METADATA:
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", value):
                safe[key] = value
            continue
        if key not in _SAFE_METRICS and key not in _SAFE_EVALUATION_FIELDS:
            continue
        if isinstance(value, bool):
            safe[key] = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            safe[key] = value
    return safe


class MonitoringService:
    """SQLite-backed operational events, measurements, and recovery evidence."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS operational_events (
                    event_id TEXT PRIMARY KEY,
                    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    request_id TEXT,
                    component TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('success', 'failure')),
                    duration_ms REAL,
                    metadata_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_operational_events_time
                ON operational_events(occurred_at)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_operational_events_component
                ON operational_events(component, operation, status)
                """
            )

    def record_event(
        self,
        *,
        component: str,
        operation: str,
        status: str,
        duration_ms: float | None = None,
        request_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if status not in {"success", "failure"}:
            raise ValueError("status must be 'success' or 'failure'")
        if not component.strip() or not operation.strip():
            raise ValueError("component and operation are required")
        if duration_ms is not None and duration_ms < 0:
            raise ValueError("duration_ms cannot be negative")

        event_id = str(uuid.uuid4())
        occurred_at = datetime.now(UTC).isoformat(timespec="microseconds")
        safe_metadata = _safe_metadata(metadata)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO operational_events (
                    event_id, occurred_at, request_id, component, operation,
                    status, duration_ms, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    occurred_at,
                    request_id,
                    component[:80],
                    operation[:100],
                    status,
                    duration_ms,
                    json.dumps(safe_metadata, sort_keys=True, allow_nan=False),
                ),
            )
        return event_id

    def record_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_ms: float,
        request_id: str | None = None,
    ) -> str:
        return self.record_event(
            component="api",
            operation=f"{method.upper()} {_safe_path(path)}",
            status="failure" if status_code >= 500 else "success",
            duration_ms=duration_ms,
            request_id=request_id,
            metadata={"status_code": status_code},
        )

    def record_batch_result(self, result: Any, *, duration_ms: float | None = None) -> str:
        status = "failure" if result.status in {"failed", "error"} or result.pending else "success"
        return self.record_event(
            component="ingestion",
            operation="batch",
            status=status,
            duration_ms=duration_ms,
            metadata={
                "processed": result.processed,
                "unchanged": result.unchanged,
                "rejected": result.rejected,
                "withdrawn": result.withdrawn,
                "pending": result.pending,
            },
        )

    def record_evaluation(
        self,
        result: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> str:
        summary = result.get("summary", {})
        metrics: dict[str, Any] = {}

        if isinstance(summary, dict):
            for name, values in summary.items():
                if name not in _SAFE_EVALUATION_METRICS or not isinstance(values, dict):
                    continue

                for stat in ("mean", "count"):
                    value = values.get(stat)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        metrics[f"metric_{name}_{stat}"] = value

        return self.record_event(
            component="evaluation",
            operation="quality_snapshot",
            status="success",
            request_id=request_id,
            metadata=metrics,
        )

    def summary(self) -> dict[str, Any]:
        with self._connect() as connection:
            totals = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS successes,
                       SUM(CASE WHEN status = 'failure' THEN 1 ELSE 0 END) AS failures,
                       AVG(duration_ms) AS average_latency_ms,
                       MAX(duration_ms) AS max_latency_ms
                FROM operational_events
                """
            ).fetchone()

            durations = [
                row["duration_ms"]
                for row in connection.execute(
                    """
                    SELECT duration_ms FROM operational_events
                    WHERE duration_ms IS NOT NULL
                    ORDER BY duration_ms
                    """
                ).fetchall()
            ]

            components = connection.execute(
                """
                SELECT component, operation, status, COUNT(*) AS count
                FROM operational_events
                GROUP BY component, operation, status
                ORDER BY component, operation, status
                """
            ).fetchall()

            latest_failures = connection.execute(
                """
                SELECT occurred_at, request_id, component, operation,
                       duration_ms, metadata_json
                FROM operational_events
                WHERE status = 'failure'
                ORDER BY occurred_at DESC, rowid DESC
                LIMIT 20
                """
            ).fetchall()

        p95 = None
        if durations:
            p95 = durations[max(0, int(0.95 * len(durations) + 0.999) - 1)]

        total = totals["total"] or 0
        return {
            "total_events": total,
            "successes": totals["successes"] or 0,
            "failures": totals["failures"] or 0,
            "average_latency_ms": totals["average_latency_ms"],
            "max_latency_ms": totals["max_latency_ms"],
            "p95_latency_ms": p95,
            "throughput_events_per_second": self._throughput(connection_count=total),
            "components": [dict(row) for row in components],
            "latest_failures": [
                {
                    **{
                        key: row[key]
                        for key in (
                            "occurred_at",
                            "request_id",
                            "component",
                            "operation",
                            "duration_ms",
                        )
                    },
                    "metadata": json.loads(row["metadata_json"]),
                }
                for row in latest_failures
            ],
        }

    def _throughput(self, *, connection_count: int) -> float:
        if connection_count == 0:
            return 0.0

        with self._connect() as connection:
            rows = connection.execute("SELECT occurred_at FROM operational_events").fetchall()

        timestamps = []
        for row in rows:
            timestamp = datetime.fromisoformat(row["occurred_at"])
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            else:
                timestamp = timestamp.astimezone(UTC)
            timestamps.append(timestamp)

        if not timestamps:
            return 0.0

        span = (max(timestamps) - min(timestamps)).total_seconds()
        if span <= 0:
            return 0.0

        return round(connection_count / span, 4)

    def export_diagnostics(self) -> dict[str, Any]:
        """Return a privacy-safe, portable operational evidence snapshot."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT occurred_at, request_id, component, operation,
                       status, duration_ms, metadata_json
                FROM operational_events
                ORDER BY occurred_at, rowid
                """
            ).fetchall()

        return {
            "schema_version": "1.0",
            "summary": self.summary(),
            "events": [
                {
                    **{
                        key: row[key]
                        for key in (
                            "occurred_at",
                            "request_id",
                            "component",
                            "operation",
                            "status",
                            "duration_ms",
                        )
                    },
                    "metadata": json.loads(row["metadata_json"]),
                }
                for row in rows
            ],
        }

    @contextmanager
    def track(
        self,
        component: str,
        operation: str,
        *,
        request_id: str | None = None,
    ) -> Iterator[None]:
        """Record success or failure without suppressing the original exception."""
        started = time.perf_counter()
        try:
            yield
        except Exception as exc:
            try:
                self.record_event(
                    component=component,
                    operation=operation,
                    status="failure",
                    duration_ms=(time.perf_counter() - started) * 1000,
                    request_id=request_id,
                    metadata={"error_type": type(exc).__name__},
                )
            except Exception:
                pass
            raise
        else:
            try:
                self.record_event(
                    component=component,
                    operation=operation,
                    status="success",
                    duration_ms=(time.perf_counter() - started) * 1000,
                    request_id=request_id,
                )
            except Exception:
                pass
