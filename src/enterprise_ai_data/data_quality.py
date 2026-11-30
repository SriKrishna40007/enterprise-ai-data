"""Reusable schema validation and data-quality reporting."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FieldRule:
    """Validation contract for one dataset field."""

    name: str
    expected_types: type | tuple[type, ...]
    required: bool = True
    nullable: bool = False
    minimum: int | float | None = None
    maximum: int | float | None = None
    allowed_values: tuple[Any, ...] | None = None
    pattern: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Field name must be non-empty.")
        types = (
            self.expected_types
            if isinstance(self.expected_types, tuple)
            else (self.expected_types,)
        )
        if not types or any(not isinstance(item, type) for item in types):
            raise ValueError("expected_types must contain valid Python types.")
        for bound in (self.minimum, self.maximum):
            if bound is not None and (
                isinstance(bound, bool) or not isinstance(bound, (int, float))
            ):
                raise ValueError("Numeric bounds must be numbers.")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum cannot exceed maximum.")
        if self.pattern is not None:
            re.compile(self.pattern)


@dataclass(frozen=True)
class DatasetSchema:
    """Named dataset schema and optional deduplication key."""

    name: str
    fields: tuple[FieldRule, ...]
    key_fields: tuple[str, ...] = ()
    allow_extra_fields: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Schema name must be non-empty.")
        names = [field.name for field in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("Schema field names must be unique.")
        unknown = set(self.key_fields) - set(names)
        if unknown:
            raise ValueError(f"Unknown deduplication key fields: {sorted(unknown)}")


@dataclass(frozen=True)
class QualityIssue:
    record_id: str
    field: str | None
    code: str
    severity: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "field": self.field,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass(frozen=True)
class DataQualityReport:
    """Immutable quality results with count reconciliation and evidence."""

    schema_name: str
    input_count: int
    valid_count: int
    rejected_count: int
    duplicate_count: int
    output_count: int
    accepted_records: tuple[dict[str, Any], ...]
    rejected_records: tuple[dict[str, Any], ...]
    duplicate_record_ids: tuple[str, ...]
    issues: tuple[QualityIssue, ...]

    def __post_init__(self) -> None:
        counts = (
            self.input_count,
            self.valid_count,
            self.rejected_count,
            self.duplicate_count,
            self.output_count,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts
        ):
            raise ValueError("Quality counts must be non-negative integers.")
        if self.valid_count + self.rejected_count != self.input_count:
            raise ValueError("Input count does not reconcile with valid and rejected.")
        if self.output_count + self.duplicate_count != self.valid_count:
            raise ValueError("Valid count does not reconcile with output and duplicates.")
        if self.output_count != len(self.accepted_records):
            raise ValueError("Output count does not match accepted records.")
        if self.rejected_count != len(self.rejected_records):
            raise ValueError("Rejected count does not match rejected evidence.")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable quality report."""
        return {
            "schema_name": self.schema_name,
            "input_count": self.input_count,
            "valid_count": self.valid_count,
            "rejected_count": self.rejected_count,
            "duplicate_count": self.duplicate_count,
            "output_count": self.output_count,
            "duplicate_record_ids": list(self.duplicate_record_ids),
            "accepted_records": list(self.accepted_records),
            "rejected_records": list(self.rejected_records),
            "issues": [issue.to_dict() for issue in self.issues],
        }


def validate_dataset(
    records: Iterable[Mapping[str, Any]],
    schema: DatasetSchema,
) -> DataQualityReport:
    """Validate records, retain rejection evidence and deduplicate valid rows.

    Deduplication keeps the first valid record for each configured key.
    Duplicate rows are valid inputs but are excluded from output_count.
    """
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    duplicate_ids: list[str] = []
    issues: list[QualityIssue] = []
    seen: set[str] = set()
    valid_count = 0
    input_count = 0
    rules = {rule.name: rule for rule in schema.fields}

    def add_issue(
        record_id: str, field: str | None, code: str, message: str, severity: str = "error"
    ) -> None:
        issues.append(QualityIssue(record_id, field, code, severity, message))

    for index, source in enumerate(records):
        input_count += 1
        if not isinstance(source, Mapping):
            record_id = str(index)
            rejected.append({"_record_index": index, "_value": repr(source)})
            add_issue(record_id, None, "invalid_record_type", "Dataset record must be a mapping.")
            continue

        row = dict(source)
        record_id = str(row.get("record_id", index))
        row_issues_before = len(issues)

        for name, rule in rules.items():
            if name not in row:
                if rule.required:
                    add_issue(record_id, name, "missing_required", "Required field is missing.")
                continue

            value = row[name]
            if value is None:
                if not rule.nullable:
                    add_issue(record_id, name, "null_value", "Field does not permit null values.")
                continue

            if isinstance(value, float) and not math.isfinite(value):
                add_issue(
                    record_id,
                    name,
                    "non_finite",
                    "Numeric value must be finite.",
                )
                continue

            types = (
                rule.expected_types
                if isinstance(rule.expected_types, tuple)
                else (rule.expected_types,)
            )
            if not isinstance(value, rule.expected_types) or (
                isinstance(value, bool)
                and bool not in types
                and any(item in (int, float) for item in types)
            ):
                expected = ", ".join(item.__name__ for item in types)
                add_issue(
                    record_id,
                    name,
                    "invalid_type",
                    f"Expected {expected}; received {type(value).__name__}.",
                )
                continue

            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if rule.minimum is not None and value < rule.minimum:
                    add_issue(
                        record_id, name, "below_minimum", f"Value must be at least {rule.minimum}."
                    )
                if rule.maximum is not None and value > rule.maximum:
                    add_issue(
                        record_id, name, "above_maximum", f"Value must be at most {rule.maximum}."
                    )

            if rule.allowed_values is not None and value not in rule.allowed_values:
                add_issue(record_id, name, "invalid_value", "Value is not in the permitted set.")

            if rule.pattern is not None and (
                not isinstance(value, str) or re.fullmatch(rule.pattern, value) is None
            ):
                add_issue(
                    record_id, name, "invalid_format", "Value does not match the required format."
                )

        if not schema.allow_extra_fields:
            for name in sorted(set(row) - set(rules)):
                add_issue(
                    record_id,
                    name,
                    "unexpected_field",
                    "Field is not defined by the dataset schema.",
                )

        record_issues = issues[row_issues_before:]
        if any(issue.severity == "error" for issue in record_issues):
            rejected.append(row)
            continue

        valid_count += 1
        if schema.key_fields:
            key = json.dumps(
                [row[name] for name in schema.key_fields],
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            if key in seen:
                duplicate_ids.append(record_id)
                add_issue(
                    record_id,
                    None,
                    "duplicate_key",
                    "Duplicate key; first valid record retained.",
                    "warning",
                )
                continue
            seen.add(key)

        accepted.append(row)

    rejected_count = len(rejected)
    duplicate_count = len(duplicate_ids)
    return DataQualityReport(
        schema_name=schema.name,
        input_count=input_count,
        valid_count=valid_count,
        rejected_count=rejected_count,
        duplicate_count=duplicate_count,
        output_count=len(accepted),
        accepted_records=tuple(accepted),
        rejected_records=tuple(rejected),
        duplicate_record_ids=tuple(duplicate_ids),
        issues=tuple(issues),
    )
