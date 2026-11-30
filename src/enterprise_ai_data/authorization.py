"""Local SQLite-backed identity and document-level authorization."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_ALLOWED_ROLES = frozenset({"admin", "analyst", "reader"})


class AuthorizationError(Exception):
    """Base exception for authorization failures."""


class AuthenticationError(AuthorizationError):
    """Raised when a credential is invalid or revoked."""


class PermissionDenied(AuthorizationError):
    """Raised when a principal lacks the requested permission."""


@dataclass(frozen=True)
class Principal:
    """Authenticated identity returned by the credential store."""

    principal_id: str
    roles: tuple[str, ...]


class DocumentAuthorizationService:
    """Manage local principals, credentials, ownership and read permissions."""

    def __init__(self, database_path: Path | str) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS principals (
                    principal_id TEXT PRIMARY KEY,
                    roles_json TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS credentials (
                    token_hash TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL
                        REFERENCES principals(principal_id),
                    active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS documents (
                    source_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL
                        REFERENCES principals(principal_id)
                );

                CREATE TABLE IF NOT EXISTS principal_document_grants (
                    source_id TEXT NOT NULL
                        REFERENCES documents(source_id) ON DELETE CASCADE,
                    principal_id TEXT NOT NULL
                        REFERENCES principals(principal_id),
                    permission TEXT NOT NULL CHECK(permission = 'read'),
                    PRIMARY KEY (source_id, principal_id, permission)
                );

                CREATE TABLE IF NOT EXISTS role_document_grants (
                    source_id TEXT NOT NULL
                        REFERENCES documents(source_id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    permission TEXT NOT NULL CHECK(permission = 'read'),
                    PRIMARY KEY (source_id, role, permission)
                );
                """
            )

    @staticmethod
    def _validate_identifier(value: str, field: str) -> None:
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise ValueError(f"{field} must be a non-empty string of at most 128 characters.")

    @staticmethod
    def _validate_roles(roles: Sequence[str]) -> tuple[str, ...]:
        if isinstance(roles, (str, bytes)):
            raise ValueError("Roles must be a sequence of role names.")

        normalized = tuple(sorted(set(roles)))
        if not normalized or any(
            not isinstance(role, str) or role not in _ALLOWED_ROLES for role in normalized
        ):
            raise ValueError("One or more roles are invalid.")
        return normalized

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create_principal(
        self,
        principal_id: str,
        roles: Sequence[str] = ("reader",),
    ) -> str:
        """Provision an identity and return its one-time bearer credential."""
        self._validate_identifier(principal_id, "Principal ID")
        normalized_roles = self._validate_roles(roles)

        token = secrets.token_urlsafe(32)
        digest = self._token_hash(token)

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO principals (principal_id, roles_json)
                VALUES (?, ?)
                """,
                (principal_id, json.dumps(normalized_roles)),
            )
            connection.execute(
                """
                INSERT INTO credentials (token_hash, principal_id)
                VALUES (?, ?)
                """,
                (digest, principal_id),
            )

        return token

    def authenticate(self, token: str) -> Principal:
        """Resolve a credential to an active, server-verified principal."""
        if not isinstance(token, str) or not token:
            raise AuthenticationError("Invalid credentials.")

        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT p.principal_id, p.roles_json
                FROM credentials AS c
                JOIN principals AS p ON p.principal_id = c.principal_id
                WHERE c.token_hash = ?
                  AND c.active = 1
                  AND p.active = 1
                """,
                (self._token_hash(token),),
            ).fetchone()

        if row is None:
            raise AuthenticationError("Invalid credentials.")

        return Principal(
            principal_id=row["principal_id"],
            roles=tuple(json.loads(row["roles_json"])),
        )

    def revoke_credentials(self, principal_id: str) -> None:
        """Revoke every credential belonging to a principal."""
        with self._connect() as connection:
            connection.execute(
                "UPDATE credentials SET active = 0 WHERE principal_id = ?",
                (principal_id,),
            )

    def deactivate_principal(self, principal_id: str) -> None:
        """Deactivate an identity and all of its credentials."""
        with self._connect() as connection:
            connection.execute(
                "UPDATE principals SET active = 0 WHERE principal_id = ?",
                (principal_id,),
            )
            connection.execute(
                "UPDATE credentials SET active = 0 WHERE principal_id = ?",
                (principal_id,),
            )

    def register_document(self, source_id: str, owner_id: str) -> None:
        """Register document ownership after trusted ingestion."""
        self._validate_identifier(source_id, "Source ID")
        self._validate_identifier(owner_id, "Owner ID")

        with self._connect() as connection:
            owner = connection.execute(
                "SELECT active FROM principals WHERE principal_id = ?",
                (owner_id,),
            ).fetchone()

            if owner is None or not owner["active"]:
                raise PermissionDenied("An active document owner is required.")

            connection.execute(
                """
                INSERT INTO documents (source_id, owner_id)
                VALUES (?, ?)
                """,
                (source_id, owner_id),
            )

    def _require_document_manager(
        self,
        connection: sqlite3.Connection,
        principal: Principal,
        source_id: str,
    ) -> None:
        row = connection.execute(
            """
            SELECT d.owner_id, p.roles_json, p.active
            FROM documents AS d
            JOIN principals AS p ON p.principal_id = ?
            WHERE d.source_id = ?
            """,
            (principal.principal_id, source_id),
        ).fetchone()

        if row is None or not row["active"]:
            raise PermissionDenied("Document access is denied.")

        roles = set(json.loads(row["roles_json"]))
        if row["owner_id"] != principal.principal_id and "admin" not in roles:
            raise PermissionDenied("Document access is denied.")

    def grant_user_read(
        self,
        grantor: Principal,
        source_id: str,
        principal_id: str,
    ) -> None:
        """Grant a user read access; only the owner or an administrator may grant."""
        with self._connect() as connection:
            self._require_document_manager(connection, grantor, source_id)

            target = connection.execute(
                "SELECT active FROM principals WHERE principal_id = ?",
                (principal_id,),
            ).fetchone()

            if target is None or not target["active"]:
                raise PermissionDenied("An active target principal is required.")

            connection.execute(
                """
                INSERT OR IGNORE INTO principal_document_grants
                    (source_id, principal_id, permission)
                VALUES (?, ?, 'read')
                """,
                (source_id, principal_id),
            )

    def grant_role_read(
        self,
        grantor: Principal,
        source_id: str,
        role: str,
    ) -> None:
        """Grant read access to active principals holding a specified role."""
        if role not in _ALLOWED_ROLES:
            raise ValueError("Unknown role.")

        with self._connect() as connection:
            self._require_document_manager(connection, grantor, source_id)
            connection.execute(
                """
                INSERT OR IGNORE INTO role_document_grants
                    (source_id, role, permission)
                VALUES (?, ?, 'read')
                """,
                (source_id, role),
            )

    def revoke_user_read(
        self,
        grantor: Principal,
        source_id: str,
        principal_id: str,
    ) -> None:
        """Revoke a user's explicit document read grant."""
        with self._connect() as connection:
            self._require_document_manager(connection, grantor, source_id)
            connection.execute(
                """
                DELETE FROM principal_document_grants
                WHERE source_id = ? AND principal_id = ?
                  AND permission = 'read'
                """,
                (source_id, principal_id),
            )

    def revoke_role_read(
        self,
        grantor: Principal,
        source_id: str,
        role: str,
    ) -> None:
        """Revoke a document read grant assigned to a role."""
        with self._connect() as connection:
            self._require_document_manager(connection, grantor, source_id)
            connection.execute(
                """
                DELETE FROM role_document_grants
                WHERE source_id = ? AND role = ?
                  AND permission = 'read'
                """,
                (source_id, role),
            )

    def ensure_ingestion_allowed(
        self,
        principal: Principal,
        source_id: str,
    ) -> bool:
        """Verify that a principal may ingest a source.

        Returns True when the source is already registered. A new source
        returns False and can be registered after successful ingestion.
        Existing ownership is never transferred by ingestion.
        """
        self._validate_identifier(source_id, "Source ID")

        with self._connect() as connection:
            identity = connection.execute(
                """
                SELECT roles_json FROM principals
                WHERE principal_id = ? AND active = 1
                """,
                (principal.principal_id,),
            ).fetchone()

            if identity is None:
                raise AuthenticationError("Principal is inactive or unknown.")

            document = connection.execute(
                "SELECT owner_id FROM documents WHERE source_id = ?",
                (source_id,),
            ).fetchone()

            if document is None:
                return False

            roles = set(json.loads(identity["roles_json"]))
            if document["owner_id"] != principal.principal_id and "admin" not in roles:
                raise PermissionDenied("Document ingestion is denied.")

            return True

    def release_ingestion_reservation(
        self,
        principal: Principal,
        source_id: str,
    ) -> bool:
        """Release an unshared ownership reservation after failed ingestion."""
        self._validate_identifier(source_id, "Source ID")

        with self._connect() as connection:
            document = connection.execute(
                "SELECT owner_id FROM documents WHERE source_id = ?",
                (source_id,),
            ).fetchone()

            if document is None or document["owner_id"] != principal.principal_id:
                return False

            grants = connection.execute(
                """
                SELECT 1 FROM principal_document_grants
                WHERE source_id = ?
                UNION ALL
                SELECT 1 FROM role_document_grants
                WHERE source_id = ?
                LIMIT 1
                """,
                (source_id, source_id),
            ).fetchone()

            if grants is not None:
                return False

            connection.execute(
                "DELETE FROM documents WHERE source_id = ? AND owner_id = ?",
                (source_id, principal.principal_id),
            )
            return connection.total_changes > 0

    def authorized_source_ids(
        self,
        principal: Principal,
        requested_source_ids: Sequence[str] | None = None,
    ) -> tuple[str, ...]:
        """Calculate server-side read scope; optional IDs can only narrow it."""
        if requested_source_ids is not None:
            if isinstance(requested_source_ids, (str, bytes)):
                raise ValueError("Requested source IDs must be a sequence.")
            if any(not isinstance(item, str) or not item.strip() for item in requested_source_ids):
                raise ValueError("Requested source IDs must be non-empty strings.")
            requested = set(requested_source_ids)
        else:
            requested = None

        with self._connect() as connection:
            identity = connection.execute(
                """
                SELECT roles_json FROM principals
                WHERE principal_id = ? AND active = 1
                """,
                (principal.principal_id,),
            ).fetchone()

            if identity is None:
                raise AuthenticationError("Principal is inactive or unknown.")

            roles = set(json.loads(identity["roles_json"]))

            if "admin" in roles:
                rows = connection.execute("SELECT source_id FROM documents").fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT DISTINCT d.source_id
                    FROM documents AS d
                    WHERE d.owner_id = ?
                       OR EXISTS (
                            SELECT 1 FROM principal_document_grants AS pg
                            WHERE pg.source_id = d.source_id
                              AND pg.principal_id = ?
                              AND pg.permission = 'read'
                       )
                       OR EXISTS (
                            SELECT 1 FROM role_document_grants AS rg
                            WHERE rg.source_id = d.source_id
                              AND rg.role IN (
                                  SELECT value FROM json_each(?)
                              )
                              AND rg.permission = 'read'
                       )
                    """,
                    (
                        principal.principal_id,
                        principal.principal_id,
                        json.dumps(sorted(roles)),
                    ),
                ).fetchall()

        permitted = {row["source_id"] for row in rows}
        if requested is not None:
            permitted.intersection_update(requested)

        return tuple(sorted(permitted))
