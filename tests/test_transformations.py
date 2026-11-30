"""Regression tests for the B18 Python and DuckDB transformation pipeline."""

import hashlib

import pytest

from enterprise_ai_data.monitoring import MonitoringService
from enterprise_ai_data.transformations import (
    BronzeRecord,
    TransformationContractError,
    TransformationCountError,
    TransformationPipeline,
    TransformationResult,
    normalize_text,
)


def make_record(
    record_id: str,
    source_id: str = "source-001",
    text: str = "  Hello   enterprise\n data!  ",
    timestamp: str = "2026-11-20T10:00:00+00:00",
) -> BronzeRecord:
    return BronzeRecord(
        record_id=record_id,
        source_id=source_id,
        original_filename=f"{record_id}.txt",
        content_sha256=hashlib.sha256(text.encode()).hexdigest(),
        ingested_at_utc=timestamp,
        parser_version="1.0",
        contract_version="1.0",
        status="accepted",
        extracted_text=text,
    )


def test_python_normalization_handles_unicode_and_line_endings():
    assert normalize_text("\ufeffCafe\u0301\r\n  data \r") == "Café\n  data"


def test_pipeline_produces_typed_silver_record():
    result = TransformationPipeline().transform([make_record("record-001")])

    assert result.input_count == 1
    assert result.valid_count == 1
    assert result.output_count == 1
    assert result.rejected_count == 0
    assert result.duplicate_count == 0
    record = result.records[0]
    assert record.normalized_text == "Hello enterprise data!"
    assert record.word_count == 3
    assert len(record.normalized_sha256) == 64
    assert record.transformation_version == "1.0"


def test_sql_deduplicates_canonical_content_within_same_source():
    first = make_record("record-001", text="same   content")
    second = make_record(
        "record-002",
        text=" same\ncontent ",
        timestamp="2026-11-20T11:00:00+00:00",
    )

    result = TransformationPipeline().transform([first, second])

    assert result.valid_count == 2
    assert result.output_count == 1
    assert result.duplicate_count == 1
    assert result.records[0].record_id == "record-001"


def test_same_content_from_different_sources_is_not_deduplicated():
    result = TransformationPipeline().transform(
        [
            make_record("record-001", source_id="source-001", text="shared"),
            make_record("record-002", source_id="source-002", text="shared"),
        ]
    )

    assert result.output_count == 2
    assert result.duplicate_count == 0


def test_invalid_mapping_is_rejected_and_counted():
    result = TransformationPipeline().transform(
        [make_record("record-001"), {"record_id": "incomplete"}]
    )

    assert result.input_count == 2
    assert result.valid_count == 1
    assert result.rejected_count == 1
    assert result.output_count == 1


def test_empty_after_normalization_is_rejected():
    invalid_record = make_record("record-001", text="valid").__dict__ | {
        "extracted_text": " \r\n\t "
    }
    result = TransformationPipeline().transform([invalid_record])

    assert result.rejected_count == 1
    assert result.output_count == 0


def test_duplicate_record_ids_are_rejected_after_first_occurrence():
    first = make_record("record-001", text="first")
    second = make_record("record-001", text="second")

    result = TransformationPipeline().transform([first, second])

    assert result.valid_count == 1
    assert result.rejected_count == 1
    assert result.records[0].normalized_text == "first"


@pytest.mark.parametrize(
    "overrides",
    [
        {"content_sha256": "not-a-hash"},
        {"status": "failed"},
        {"record_id": ""},
        {"extracted_text": ""},
    ],
)
def test_bronze_contract_rejects_invalid_values(overrides):
    values = make_record("record-001").__dict__ | overrides
    with pytest.raises(TransformationContractError):
        BronzeRecord(**values)


def test_mapping_contract_rejects_missing_fields():
    with pytest.raises(TransformationContractError, match="missing required fields"):
        BronzeRecord.from_mapping({"record_id": "record-001"})


def test_pipeline_accepts_generators_and_empty_input():
    pipeline = TransformationPipeline()
    generated = (make_record(f"record-{index}") for index in range(3))

    result = pipeline.transform(generated)
    empty = pipeline.transform([])

    assert result.input_count == 3
    assert result.output_count == 1
    assert result.duplicate_count == 2
    assert empty.input_count == empty.output_count == 0
    assert empty.records == ()


def test_pipeline_order_and_results_are_deterministic():
    records = [
        make_record("record-z", source_id="source-z", text="z"),
        make_record("record-b", source_id="source-b", text="b"),
        make_record("record-a", source_id="source-b", text="a"),
    ]

    first = TransformationPipeline().transform(records)
    second = TransformationPipeline().transform(records)

    assert first.records == second.records
    assert [(item.source_id, item.record_id) for item in first.records] == [
        ("source-b", "record-a"),
        ("source-b", "record-b"),
        ("source-z", "record-z"),
    ]


def test_result_rejects_inconsistent_counts():
    with pytest.raises(TransformationCountError):
        TransformationResult(
            input_count=2,
            valid_count=2,
            output_count=1,
            rejected_count=0,
            duplicate_count=0,
            records=(),
        )


def test_sql_result_preserves_bronze_lineage():
    bronze = make_record("record-001")
    result = TransformationPipeline().transform([bronze])
    silver = result.records[0]

    assert silver.record_id == bronze.record_id
    assert silver.source_id == bronze.source_id
    assert silver.bronze_sha256 == bronze.content_sha256
    assert silver.parser_version == bronze.parser_version
    assert silver.contract_version == bronze.contract_version


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-11-20T10:00:00",
        "not-a-timestamp",
        "2026-11-20T10:00:00+05:30",
    ],
)
def test_bronze_contract_rejects_non_utc_or_invalid_timestamps(timestamp):
    values = make_record("record-001").__dict__ | {"ingested_at_utc": timestamp}
    with pytest.raises(TransformationContractError):
        BronzeRecord(**values)


@pytest.mark.parametrize(
    "field,value",
    [
        ("parser_version", "9.9"),
        ("contract_version", "9.9"),
    ],
)
def test_bronze_contract_rejects_unsupported_versions(field, value):
    values = make_record("record-001").__dict__ | {field: value}
    with pytest.raises(TransformationContractError, match="Unsupported"):
        BronzeRecord(**values)


def test_invalid_record_does_not_reserve_record_id():
    invalid_record = make_record("record-001", text="valid").__dict__ | {
        "extracted_text": " \r\n\t "
    }
    valid_record = make_record("record-001", text="valid content")

    result = TransformationPipeline().transform([invalid_record, valid_record])

    assert result.input_count == 2
    assert result.rejected_count == 1
    assert result.valid_count == 1
    assert result.output_count == 1
    assert result.records[0].normalized_text == "valid content"


def test_pipeline_records_operational_metrics_and_duplicate_count(tmp_path):
    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")
    pipeline = TransformationPipeline(monitoring=monitoring)

    result = pipeline.transform(
        [
            make_record("record-001", text="same content"),
            make_record(
                "record-002",
                text="same   content",
                timestamp="2026-11-20T11:00:00+00:00",
            ),
        ]
    )

    event = monitoring.export_diagnostics()["events"][0]
    assert result.duplicate_count == 1
    assert event["component"] == "transformation"
    assert event["operation"] == "bronze_to_silver"
    assert event["status"] == "success"
    assert event["metadata"] == {
        "records_in": 2,
        "records_out": 1,
        "rejected": 0,
        "duplicate_count": 1,
    }
