"""Immutable schema registry and compatibility checks for dataset evolution."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from enterprise_ai_data.data_quality import DatasetSchema, FieldRule

_VERSION_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_SUPPORTED_TYPES = {
    "builtins.bool": bool,
    "builtins.bytes": bytes,
    "builtins.float": float,
    "builtins.int": int,
    "builtins.str": str,
}


class SchemaCompatibilityError(ValueError):
    """Raised when a schema change violates the versioning policy."""


@dataclass(frozen=True)
class RegisteredSchema:
    """A persisted, immutable schema definition."""

    schema: DatasetSchema
    version: str
    fingerprint: str
    compatibility: str
    created_at: str


def _parse_version(version: str) -> tuple[int, int, int]:
    if not isinstance(version, str):
        raise ValueError("Schema version must be a semantic version string.")
    match = _VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError("Schema version must use major.minor.patch format.")
    return tuple(int(part) for part in match.groups())


def _type_name(value: type) -> str:
    name = f"{value.__module__}.{value.__qualname__}"
    if name not in _SUPPORTED_TYPES:
        raise ValueError(f"Unsupported schema field type: {name}")
    return name


def _schema_definition(schema: DatasetSchema) -> dict[str, Any]:
    fields = []
    for rule in schema.fields:
        types = (
            rule.expected_types
            if isinstance(rule.expected_types, tuple)
            else (rule.expected_types,)
        )
        try:
            allowed_values = (
                json.loads(json.dumps(rule.allowed_values, sort_keys=True))
                if rule.allowed_values is not None
                else None
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Allowed values for field {rule.name!r} must be JSON-serializable."
            ) from exc

        fields.append(
            {
                "name": rule.name,
                "expected_types": [_type_name(item) for item in types],
                "required": rule.required,
                "nullable": rule.nullable,
                "minimum": rule.minimum,
                "maximum": rule.maximum,
                "allowed_values": allowed_values,
                "pattern": rule.pattern,
            }
        )

    return {
        "name": schema.name,
        "fields": fields,
        "key_fields": list(schema.key_fields),
        "allow_extra_fields": schema.allow_extra_fields,
    }


def _canonical_json(definition: dict[str, Any]) -> str:
    return json.dumps(
        definition,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _restore_schema(definition: dict[str, Any]) -> DatasetSchema:
    fields = []
    for item in definition["fields"]:
        try:
            types = tuple(_SUPPORTED_TYPES[name] for name in item["expected_types"])
        except KeyError as exc:
            raise ValueError(
                f"Stored schema contains an unsupported field type: {exc.args[0]}"
            ) from exc

        fields.append(
            FieldRule(
                name=item["name"],
                expected_types=types[0] if len(types) == 1 else types,
                required=item["required"],
                nullable=item["nullable"],
                minimum=item["minimum"],
                maximum=item["maximum"],
                allowed_values=(
                    tuple(item["allowed_values"])
                    if isinstance(item["allowed_values"], list)
                    else item["allowed_values"]
                ),
                pattern=item["pattern"],
            )
        )

    return DatasetSchema(
        name=definition["name"],
        fields=tuple(fields),
        key_fields=tuple(definition["key_fields"]),
        allow_extra_fields=definition["allow_extra_fields"],
    )


def _compatible_addition(
    previous: dict[str, Any],
    current: dict[str, Any],
) -> bool:
    """Only optional additions are compatible; existing contracts stay unchanged."""
    if (
        previous["name"] != current["name"]
        or previous["key_fields"] != current["key_fields"]
        or previous["allow_extra_fields"] != current["allow_extra_fields"]
    ):
        return False

    old_fields = {item["name"]: item for item in previous["fields"]}
    new_fields = {item["name"]: item for item in current["fields"]}

    for name, old_rule in old_fields.items():
        if new_fields.get(name) != old_rule:
            return False

    additions = set(new_fields) - set(old_fields)
    return all(new_fields[name]["required"] is False for name in additions)


class SchemaRegistry:
    """SQLite-backed registry retaining every published schema version."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS dataset_schemas (
                    schema_name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    contract_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    compatibility TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (schema_name, version)
                );

                CREATE TABLE IF NOT EXISTS dataset_schema_heads (
                    schema_name TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    FOREIGN KEY (schema_name, version)
                        REFERENCES dataset_schemas(schema_name, version)
                );
                """
            )

    def register(
        self,
        schema: DatasetSchema,
        version: str,
        *,
        allow_breaking: bool = False,
    ) -> RegisteredSchema:
        """Register a new immutable version under the compatibility policy."""
        if not isinstance(schema, DatasetSchema):
            raise TypeError("schema must be a DatasetSchema.")
        if not isinstance(allow_breaking, bool):
            raise TypeError("allow_breaking must be a boolean.")

        requested = _parse_version(version)
        definition = _schema_definition(schema)
        encoded = _canonical_json(definition)
        fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()

        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT * FROM dataset_schemas
                WHERE schema_name = ? AND version = ?
                """,
                (schema.name, version),
            ).fetchone()

            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise SchemaCompatibilityError(
                        "A registered schema version cannot be modified."
                    )
                return self._registered(existing)

            head = connection.execute(
                """
                SELECT s.* FROM dataset_schema_heads AS h
                JOIN dataset_schemas AS s
                  ON s.schema_name = h.schema_name AND s.version = h.version
                WHERE h.schema_name = ?
                """,
                (schema.name,),
            ).fetchone()

            compatibility = "initial"
            if head is not None:
                previous_version = _parse_version(head["version"])
                previous_definition = json.loads(head["contract_json"])

                if requested <= previous_version:
                    raise SchemaCompatibilityError(
                        "New schema versions must be greater than the current version."
                    )

                if fingerprint == head["fingerprint"]:
                    if requested[:2] != previous_version[:2]:
                        raise SchemaCompatibilityError(
                            "An unchanged schema must use a patch version."
                        )
                    compatibility = "patch"
                elif _compatible_addition(previous_definition, definition):
                    if requested[0] != previous_version[0]:
                        raise SchemaCompatibilityError(
                            "Compatible additions must retain the current major version."
                        )
                    if requested[1] <= previous_version[1]:
                        raise SchemaCompatibilityError(
                            "Compatible additions require a higher minor version."
                        )
                    compatibility = "backward-compatible"
                else:
                    if not allow_breaking:
                        raise SchemaCompatibilityError(
                            "Incompatible schema change rejected; register a new major "
                            "version with allow_breaking=True."
                        )
                    if requested[0] <= previous_version[0]:
                        raise SchemaCompatibilityError(
                            "Breaking changes require a higher major version."
                        )
                    compatibility = "breaking"

            connection.execute(
                """
                INSERT INTO dataset_schemas (
                    schema_name, version, contract_json, fingerprint, compatibility
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (schema.name, version, encoded, fingerprint, compatibility),
            )
            connection.execute(
                """
                INSERT INTO dataset_schema_heads (schema_name, version)
                VALUES (?, ?)
                ON CONFLICT(schema_name) DO UPDATE SET version = excluded.version
                """,
                (schema.name, version),
            )

            row = connection.execute(
                """
                SELECT * FROM dataset_schemas
                WHERE schema_name = ? AND version = ?
                """,
                (schema.name, version),
            ).fetchone()

        return self._registered(row)

    @staticmethod
    def _registered(row: sqlite3.Row) -> RegisteredSchema:
        return RegisteredSchema(
            schema=_restore_schema(json.loads(row["contract_json"])),
            version=row["version"],
            fingerprint=row["fingerprint"],
            compatibility=row["compatibility"],
            created_at=row["created_at"],
        )

    def get(self, schema_name: str, version: str) -> RegisteredSchema:
        """Retrieve an exact historical schema version."""
        _parse_version(version)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM dataset_schemas
                WHERE schema_name = ? AND version = ?
                """,
                (schema_name, version),
            ).fetchone()

        if row is None:
            raise KeyError(f"Unknown schema version: {schema_name}@{version}")
        return self._registered(row)

    def get_latest(self, schema_name: str) -> RegisteredSchema:
        """Retrieve the currently registered version."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT s.* FROM dataset_schema_heads AS h
                JOIN dataset_schemas AS s
                  ON s.schema_name = h.schema_name AND s.version = h.version
                WHERE h.schema_name = ?
                """,
                (schema_name,),
            ).fetchone()

        if row is None:
            raise KeyError(f"Unknown schema: {schema_name}")
        return self._registered(row)

    def list_versions(self, schema_name: str) -> tuple[str, ...]:
        """Return all historical versions in semantic order."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT version FROM dataset_schemas
                WHERE schema_name = ?
                """,
                (schema_name,),
            ).fetchall()

        return tuple(
            sorted(
                (row["version"] for row in rows),
                key=_parse_version,
            )
        )
