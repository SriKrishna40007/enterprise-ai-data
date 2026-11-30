"""Tests for B21 schema validation and data-quality reporting."""

import json

import pytest

from enterprise_ai_data.data_quality import (
    DatasetSchema,
    FieldRule,
    validate_dataset,
)


@pytest.fixture
def schema():
    return DatasetSchema(
        name="customers",
        fields=(
            FieldRule("record_id", str),
            FieldRule("name", str),
            FieldRule("age", int, minimum=0, maximum=120),
            FieldRule(
                "email",
                str,
                required=False,
                nullable=True,
                pattern=r"[^@\s]+@[^@\s]+\.[^@\s]+",
            ),
        ),
        key_fields=("record_id",),
    )


def test_valid_records_and_optional_fields(schema):
    report = validate_dataset(
        [
            {"record_id": "1", "name": "Ada", "age": 36},
            {"record_id": "2", "name": "Lin", "age": 28, "email": None},
        ],
        schema,
    )
    assert report.input_count == 2
    assert report.valid_count == 2
    assert report.output_count == 2
    assert report.rejected_count == 0


def test_missing_required_and_unexpected_fields(schema):
    report = validate_dataset(
        [{"record_id": "1", "age": 20, "unexpected": True}],
        schema,
    )
    codes = {issue.code for issue in report.issues}
    assert {"missing_required", "unexpected_field"} <= codes
    assert report.rejected_count == 1
    assert report.rejected_records[0]["record_id"] == "1"


def test_wrong_type_and_boolean_not_accepted_as_integer(schema):
    report = validate_dataset(
        [{"record_id": "1", "name": "Ada", "age": True}],
        schema,
    )
    assert report.rejected_count == 1
    assert any(issue.code == "invalid_type" for issue in report.issues)


@pytest.mark.parametrize(
    ("age", "expected_code"),
    [(-1, "below_minimum"), (121, "above_maximum"), (float("nan"), "non_finite")],
)
def test_out_of_range_and_non_finite_values(schema, age, expected_code):
    report = validate_dataset(
        [{"record_id": "1", "name": "Ada", "age": age}],
        schema,
    )
    assert report.rejected_count == 1
    assert any(issue.code == expected_code for issue in report.issues)


def test_null_and_malformed_values_are_rejected(schema):
    report = validate_dataset(
        [{"record_id": "1", "name": None, "age": 20, "email": "not-an-email"}],
        schema,
    )
    codes = {issue.code for issue in report.issues}
    assert {"null_value", "invalid_format"} <= codes
    assert report.rejected_count == 1


def test_duplicate_detection_keeps_first_valid_record(schema):
    report = validate_dataset(
        [
            {"record_id": "1", "name": "Ada", "age": 36},
            {"record_id": "1", "name": "Ada Lovelace", "age": 37},
            {"record_id": "2", "name": "Lin", "age": 28},
        ],
        schema,
    )
    assert report.input_count == 3
    assert report.valid_count == 3
    assert report.output_count == 2
    assert report.duplicate_count == 1
    assert report.duplicate_record_ids == ("1",)
    assert report.accepted_records[0]["name"] == "Ada"
    assert report.rejected_count == 0


def test_non_mapping_record_is_retained_as_rejection_evidence(schema):
    report = validate_dataset(["not-a-record"], schema)
    assert report.input_count == 1
    assert report.rejected_count == 1
    assert report.rejected_records[0]["_value"] == "'not-a-record'"


def test_report_is_json_serializable_and_reconciled(schema):
    report = validate_dataset(
        [
            {"record_id": "1", "name": "Ada", "age": 36},
            {"record_id": "2", "name": "Lin", "age": 200},
        ],
        schema,
    )
    payload = report.to_dict()
    json.dumps(payload)
    assert payload["input_count"] == (
        payload["output_count"] + payload["duplicate_count"] + payload["rejected_count"]
    )


def test_schema_rejects_duplicate_and_unknown_key_fields():
    with pytest.raises(ValueError, match="unique"):
        DatasetSchema(
            "bad",
            (FieldRule("id", str), FieldRule("id", str)),
        )
    with pytest.raises(ValueError, match="Unknown"):
        DatasetSchema("bad", (FieldRule("id", str),), key_fields=("missing",))


def test_field_rule_rejects_invalid_range():
    with pytest.raises(ValueError, match="minimum"):
        FieldRule("age", int, minimum=10, maximum=1)
