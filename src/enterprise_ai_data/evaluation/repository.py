"""Local SQLite persistence for repeatable evaluation runs."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class EvaluationRepository:
    """Persist immutable evaluation run records in a local SQLite database."""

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
                CREATE TABLE IF NOT EXISTS evaluation_runs (
                    run_id TEXT PRIMARY KEY,
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    dataset_sha256 TEXT NOT NULL,
                    config_fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    result_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_evaluation_runs_dataset
                ON evaluation_runs(dataset_id, dataset_version, created_at)
                """
            )

    def save(self, result: Mapping[str, Any]) -> None:
        required = {
            "run_id",
            "dataset_id",
            "dataset_version",
            "dataset_sha256",
            "config_fingerprint",
            "created_at",
        }
        missing = required - set(result)
        if missing:
            raise ValueError(f"Evaluation result missing fields: {sorted(missing)}")

        payload = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO evaluation_runs (
                    run_id, dataset_id, dataset_version, dataset_sha256,
                    config_fingerprint, created_at, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result["run_id"],
                    result["dataset_id"],
                    result["dataset_version"],
                    result["dataset_sha256"],
                    result["config_fingerprint"],
                    result["created_at"],
                    payload,
                ),
            )

    def load(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT result_json FROM evaluation_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return json.loads(row["result_json"]) if row else None

    def list_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT run_id, dataset_id, dataset_version, dataset_sha256,
                       config_fingerprint, created_at
                FROM evaluation_runs
                ORDER BY created_at DESC, run_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]
