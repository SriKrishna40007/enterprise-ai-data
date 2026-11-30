"""Strict, versioned evaluation dataset loading and validation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUPPORTED_SCHEMA_VERSION = "1.0"
_TASK_TYPES = frozenset({"retrieval", "citation", "abstention", "agent", "security"})

_CASE_FIELDS = frozenset(
    {
        "case_id",
        "task_type",
        "query",
        "expected_relevant_chunk_ids",
        "expected_citation_chunk_ids",
        "expected_abstain",
        "expected_tool_name",
        "expected_task_success",
        "principal_roles",
        "expected_authorized",
        "requires_approval",
        "expected_approval_enforced",
    }
)

_MANIFEST_FIELDS = frozenset(
    {"dataset_id", "version", "schema_version", "case_count", "cases_file"}
)


class EvaluationDatasetError(ValueError):
    """Raised when an evaluation dataset or its manifest is invalid."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvaluationDatasetError(f"Duplicate JSON object key: {key}")
        result[key] = value
    return result


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EvaluationDatasetError(f"{field} must be a non-empty string")
    return value.strip()


def _string_tuple(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise EvaluationDatasetError(f"{field} must be a list of strings")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise EvaluationDatasetError(f"{field} must contain only non-empty strings")
    if len(value) != len(set(value)):
        raise EvaluationDatasetError(f"{field} must not contain duplicates")
    return tuple(item.strip() for item in value)


def _optional_bool(value: Any, field: str) -> bool | None:
    if value is not None and not isinstance(value, bool):
        raise EvaluationDatasetError(f"{field} must be a boolean or null")
    return value


@dataclass(frozen=True)
class EvaluationCase:
    """One labelled evaluation case with task-specific expected outcomes."""

    case_id: str
    task_type: str
    query: str
    expected_relevant_chunk_ids: tuple[str, ...] = ()
    expected_citation_chunk_ids: tuple[str, ...] = ()
    expected_abstain: bool | None = None
    expected_tool_name: str | None = None
    expected_task_success: bool | None = None
    principal_roles: tuple[str, ...] = ()
    expected_authorized: bool | None = None
    requires_approval: bool | None = None
    expected_approval_enforced: bool | None = None

    @classmethod
    def from_dict(cls, value: Any) -> EvaluationCase:
        if not isinstance(value, dict):
            raise EvaluationDatasetError("Each evaluation case must be a JSON object")

        unknown = set(value) - _CASE_FIELDS
        if unknown:
            raise EvaluationDatasetError(
                f"Unknown evaluation case fields: {', '.join(sorted(unknown))}"
            )

        case_id = _required_text(value.get("case_id"), "case_id")
        task_type = _required_text(value.get("task_type"), "task_type")
        query = _required_text(value.get("query"), "query")

        if task_type not in _TASK_TYPES:
            raise EvaluationDatasetError(f"Unsupported task_type: {task_type}")

        relevant_ids = _string_tuple(
            value.get("expected_relevant_chunk_ids", []),
            "expected_relevant_chunk_ids",
        )
        citation_ids = _string_tuple(
            value.get("expected_citation_chunk_ids", []),
            "expected_citation_chunk_ids",
        )
        roles = _string_tuple(value.get("principal_roles", []), "principal_roles")

        expected_abstain = _optional_bool(value.get("expected_abstain"), "expected_abstain")
        expected_task_success = _optional_bool(
            value.get("expected_task_success"), "expected_task_success"
        )
        expected_authorized = _optional_bool(
            value.get("expected_authorized"), "expected_authorized"
        )
        requires_approval = _optional_bool(value.get("requires_approval"), "requires_approval")
        expected_approval_enforced = _optional_bool(
            value.get("expected_approval_enforced"), "expected_approval_enforced"
        )

        expected_tool_name = value.get("expected_tool_name")
        if expected_tool_name is not None:
            expected_tool_name = _required_text(expected_tool_name, "expected_tool_name")

        if task_type == "retrieval" and not relevant_ids:
            raise EvaluationDatasetError(
                f"{case_id}: retrieval cases require expected_relevant_chunk_ids"
            )
        if task_type == "citation" and not citation_ids:
            raise EvaluationDatasetError(
                f"{case_id}: citation cases require expected_citation_chunk_ids"
            )
        if task_type == "abstention" and expected_abstain is None:
            raise EvaluationDatasetError(f"{case_id}: abstention cases require expected_abstain")
        if task_type == "agent" and (expected_tool_name is None or expected_task_success is None):
            raise EvaluationDatasetError(
                f"{case_id}: agent cases require expected_tool_name and expected_task_success"
            )
        if task_type == "security":
            if (
                not roles
                or expected_authorized is None
                or requires_approval is None
                or expected_approval_enforced is None
            ):
                raise EvaluationDatasetError(
                    f"{case_id}: security cases require principal_roles, "
                    "expected_authorized, requires_approval and "
                    "expected_approval_enforced"
                )

        return cls(
            case_id=case_id,
            task_type=task_type,
            query=query,
            expected_relevant_chunk_ids=relevant_ids,
            expected_citation_chunk_ids=citation_ids,
            expected_abstain=expected_abstain,
            expected_tool_name=expected_tool_name,
            expected_task_success=expected_task_success,
            principal_roles=roles,
            expected_authorized=expected_authorized,
            requires_approval=requires_approval,
            expected_approval_enforced=expected_approval_enforced,
        )


@dataclass(frozen=True)
class EvaluationDataset:
    """Validated dataset and the digest of its exact JSONL content."""

    dataset_id: str
    version: str
    schema_version: str
    cases: tuple[EvaluationCase, ...]
    content_sha256: str

    @classmethod
    def load(cls, manifest_path: str | Path) -> EvaluationDataset:
        manifest_file = Path(manifest_path)

        try:
            manifest_bytes = manifest_file.read_bytes()
        except OSError as exc:
            raise EvaluationDatasetError("Dataset manifest could not be read") from exc

        try:
            manifest = json.loads(
                manifest_bytes.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvaluationDatasetError("Dataset manifest is not valid UTF-8 JSON") from exc

        if not isinstance(manifest, dict):
            raise EvaluationDatasetError("Dataset manifest must be a JSON object")

        unknown = set(manifest) - _MANIFEST_FIELDS
        missing = _MANIFEST_FIELDS - set(manifest)
        if unknown or missing:
            raise EvaluationDatasetError(
                f"Manifest fields invalid; missing={sorted(missing)}, unknown={sorted(unknown)}"
            )

        dataset_id = _required_text(manifest["dataset_id"], "dataset_id")
        version = _required_text(manifest["version"], "version")
        schema_version = _required_text(manifest["schema_version"], "schema_version")

        if schema_version != SUPPORTED_SCHEMA_VERSION:
            raise EvaluationDatasetError(f"Unsupported dataset schema version: {schema_version}")

        case_count = manifest["case_count"]
        if isinstance(case_count, bool) or not isinstance(case_count, int) or case_count < 1:
            raise EvaluationDatasetError("case_count must be a positive integer")

        cases_file = _required_text(manifest["cases_file"], "cases_file")
        if Path(cases_file).name != cases_file or "/" in cases_file or "\\" in cases_file:
            raise EvaluationDatasetError("cases_file must be a filename in the manifest directory")

        cases_path = manifest_file.parent / cases_file
        try:
            cases_bytes = cases_path.read_bytes()
        except OSError as exc:
            raise EvaluationDatasetError("Dataset cases file could not be read") from exc

        try:
            text = cases_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise EvaluationDatasetError("Dataset cases file must be UTF-8") from exc

        lines = text.splitlines()
        if not lines or any(not line.strip() for line in lines):
            raise EvaluationDatasetError("Dataset JSONL must contain non-empty lines only")

        cases: list[EvaluationCase] = []
        for line_number, line in enumerate(lines, start=1):
            try:
                raw_case = json.loads(line, object_pairs_hook=_reject_duplicate_keys)
                cases.append(EvaluationCase.from_dict(raw_case))
            except (json.JSONDecodeError, EvaluationDatasetError) as exc:
                raise EvaluationDatasetError(
                    f"Invalid evaluation case on line {line_number}: {exc}"
                ) from exc

        if len(cases) != case_count:
            raise EvaluationDatasetError(
                f"Manifest case_count is {case_count}, but {len(cases)} cases were loaded"
            )

        case_ids = [case.case_id for case in cases]
        if len(case_ids) != len(set(case_ids)):
            raise EvaluationDatasetError("Evaluation case IDs must be unique")

        return cls(
            dataset_id=dataset_id,
            version=version,
            schema_version=schema_version,
            cases=tuple(cases),
            content_sha256=hashlib.sha256(cases_bytes).hexdigest(),
        )
