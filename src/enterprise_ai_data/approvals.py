"""Persistent, action-bound human approval for restricted tool execution."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from enterprise_ai_data.authorization import Principal


class ApprovalError(Exception):
    """Base approval service error."""


class ApprovalNotFoundError(ApprovalError):
    """Raised when an approval request does not exist."""


class ApprovalDeniedError(ApprovalError):
    """Raised when an approval operation is not authorised or valid."""


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    CONSUMED = "consumed"


@dataclass(frozen=True)
class Approval:
    approval_id: str
    workflow_id: str
    step_id: str
    tool_name: str
    requester_id: str
    action_digest: str
    status: ApprovalStatus
    created_at: float
    expires_at: float
    decided_by: str | None
    decided_at: float | None


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ApprovalDeniedError("Action arguments must be finite JSON data") from exc


def _action_digest(
    workflow_id: str,
    step_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    requester_id: str,
) -> str:
    payload = {
        "workflow_id": workflow_id,
        "step_id": step_id,
        "tool_name": tool_name,
        "arguments": arguments,
        "requester_id": requester_id,
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


class ApprovalService:
    """SQLite-backed approval requests bound to immutable action details."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    requester_id TEXT NOT NULL,
                    action_digest TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    decided_by TEXT,
                    decided_at REAL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approvals_action
                ON approvals(workflow_id, step_id, status)
                """
            )

    @staticmethod
    def _require_principal(principal: Principal) -> None:
        if not isinstance(principal, Principal) or not principal.principal_id:
            raise ApprovalDeniedError("An authenticated principal is required")

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Approval:
        return Approval(
            approval_id=row["approval_id"],
            workflow_id=row["workflow_id"],
            step_id=row["step_id"],
            tool_name=row["tool_name"],
            requester_id=row["requester_id"],
            action_digest=row["action_digest"],
            status=ApprovalStatus(row["status"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            decided_by=row["decided_by"],
            decided_at=row["decided_at"],
        )

    def request(
        self,
        *,
        workflow_id: str,
        step_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        requester: Principal,
        expires_in_seconds: int = 900,
    ) -> Approval:
        self._require_principal(requester)
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (workflow_id, step_id, tool_name)
        ):
            raise ApprovalDeniedError("Workflow, step and tool identifiers are required")
        if not isinstance(arguments, dict):
            raise ApprovalDeniedError("Action arguments must be an object")
        if (
            isinstance(expires_in_seconds, bool)
            or not isinstance(expires_in_seconds, int)
            or not 1 <= expires_in_seconds <= 86400
        ):
            raise ApprovalDeniedError("Approval expiry must be between 1 and 86400 seconds")

        # Round-trip to detach caller-owned mutable data before hashing.
        safe_arguments = json.loads(_canonical_json(arguments))
        digest = _action_digest(
            workflow_id, step_id, tool_name, safe_arguments, requester.principal_id
        )
        now = time.time()
        approval_id = secrets.token_urlsafe(24)

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO approvals (
                    approval_id, workflow_id, step_id, tool_name, requester_id,
                    action_digest, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    workflow_id,
                    step_id,
                    tool_name,
                    requester.principal_id,
                    digest,
                    ApprovalStatus.PENDING.value,
                    now,
                    now + expires_in_seconds,
                ),
            )
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return self._from_row(row)

    def get(self, approval_id: str) -> Approval:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        if row is None:
            raise ApprovalNotFoundError("Approval request does not exist")
        return self._from_row(row)

    def decide(
        self,
        approval_id: str,
        *,
        approver: Principal,
        approved: bool,
    ) -> Approval:
        self._require_principal(approver)
        if "admin" not in approver.roles:
            raise ApprovalDeniedError("An admin role is required to decide approvals")
        if not isinstance(approved, bool):
            raise ApprovalDeniedError("Approval decision must be boolean")

        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise ApprovalNotFoundError("Approval request does not exist")
            if row["requester_id"] == approver.principal_id:
                raise ApprovalDeniedError("Requesters cannot approve or reject their own actions")
            if row["status"] != ApprovalStatus.PENDING.value:
                raise ApprovalDeniedError("Approval request is no longer pending")
            if now >= row["expires_at"]:
                connection.execute(
                    "UPDATE approvals SET status = ? WHERE approval_id = ?",
                    (ApprovalStatus.EXPIRED.value, approval_id),
                )
                connection.commit()
                raise ApprovalDeniedError("Approval request has expired")

            status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
            connection.execute(
                """
                UPDATE approvals
                SET status = ?, decided_by = ?, decided_at = ?
                WHERE approval_id = ? AND status = ?
                """,
                (
                    status.value,
                    approver.principal_id,
                    now,
                    approval_id,
                    ApprovalStatus.PENDING.value,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return self._from_row(updated)

    def cancel(self, approval_id: str, *, actor: Principal) -> Approval:
        self._require_principal(actor)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise ApprovalNotFoundError("Approval request does not exist")
            if actor.principal_id != row["requester_id"] and "admin" not in actor.roles:
                raise ApprovalDeniedError("Only the requester or an admin may cancel this request")
            if row["status"] != ApprovalStatus.PENDING.value:
                raise ApprovalDeniedError("Only pending approval requests can be cancelled")
            connection.execute(
                "UPDATE approvals SET status = ? WHERE approval_id = ?",
                (ApprovalStatus.CANCELLED.value, approval_id),
            )
            updated = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return self._from_row(updated)

    def consume(
        self,
        approval_id: str,
        *,
        workflow_id: str,
        step_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        requester: Principal,
    ) -> Approval:
        """Atomically consume an approval for one exact action, once only."""
        self._require_principal(requester)
        expected_digest = _action_digest(
            workflow_id, step_id, tool_name, arguments, requester.principal_id
        )
        now = time.time()

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise ApprovalNotFoundError("Approval request does not exist")
            if row["status"] != ApprovalStatus.APPROVED.value:
                raise ApprovalDeniedError("A currently approved request is required")
            if now >= row["expires_at"]:
                connection.execute(
                    "UPDATE approvals SET status = ? WHERE approval_id = ?",
                    (ApprovalStatus.EXPIRED.value, approval_id),
                )
                connection.commit()
                raise ApprovalDeniedError("Approval request has expired")

            stored_matches = (
                row["workflow_id"] == workflow_id
                and row["step_id"] == step_id
                and row["tool_name"] == tool_name
                and row["requester_id"] == requester.principal_id
                and hmac.compare_digest(row["action_digest"], expected_digest)
            )
            if not stored_matches:
                raise ApprovalDeniedError("Approval does not match the proposed action")

            cursor = connection.execute(
                """
                UPDATE approvals
                SET status = ?
                WHERE approval_id = ? AND status = ?
                """,
                (
                    ApprovalStatus.CONSUMED.value,
                    approval_id,
                    ApprovalStatus.APPROVED.value,
                ),
            )
            if cursor.rowcount != 1:
                raise ApprovalDeniedError("Approval has already been consumed")
            updated = connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        return self._from_row(updated)
