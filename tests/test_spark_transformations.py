"""Local PySpark and partitioned Parquet regression tests for B19."""

import hashlib
from datetime import date

import pytest

from enterprise_ai_data.spark_transformations import (
    PARQUET_SCHEMA,
    ParquetDatasetStore,
    ParquetDatasetValidationError,
    SparkRecordContractError,
    SparkSilverTransformer,
    create_local_spark,
)
from enterprise_ai_data.transformations import SilverRecord


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    warehouse = tmp_path_factory.mktemp("spark-warehouse")
    session = create_local_spark(
        app_name="enterprise-ai-data-b19-tests",
        warehouse_dir=warehouse,
        master="local[2]",
    )
    yield session
    session.stop()


def make_silver(
    record_id: str,
    source_id: str = "source-001",
    text: str = "Hello enterprise data",
    timestamp: str = "2026-11-20T10:00:00+00:00",
) -> SilverRecord:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return SilverRecord(
        record_id=record_id,
        source_id=source_id,
        original_filename=f"{record_id}.txt",
        bronze_sha256=digest,
        normalized_sha256=digest,
        normalized_text=text,
        word_count=len(text.split()),
        ingested_at_utc=timestamp,
        parser_version="1.0",
        contract_version="1.0",
    )


def test_spark_transformer_preserves_lineage_and_derives_fields(spark):
    records = [
        make_silver("record-b", text="  Café   data\r\nplatform "),
        make_silver("record-a", source_id="source-002", text="enterprise analytics"),
    ]

    result = SparkSilverTransformer(spark).transform(records)
    rows = result.collect()

    assert result.count() == 2
    assert [(row.source_id, row.record_id) for row in rows] == [
        ("source-001", "record-b"),
        ("source-002", "record-a"),
    ]
    first = rows[0]
    assert first.normalized_text == "Café data platform"
    assert first.word_count == 3
    assert first.normalized_sha256 == hashlib.sha256(b"Caf\xc3\xa9 data platform").hexdigest()
    assert first.bronze_sha256 == records[0].bronze_sha256
    assert first.ingestion_date == date(2026, 11, 20)


def test_spark_transformer_accepts_empty_input(spark):
    result = SparkSilverTransformer(spark).transform([])

    assert result.count() == 0
    assert "ingestion_date" in result.columns


def test_spark_transformer_rejects_missing_fields(spark):
    with pytest.raises(SparkRecordContractError, match="missing required fields"):
        SparkSilverTransformer(spark).transform([{"record_id": "incomplete"}])


def test_spark_transformer_rejects_invalid_digest(spark):
    record = make_silver("record-001").to_dict()
    record["normalized_sha256"] = "invalid"

    with pytest.raises(SparkRecordContractError, match="SHA-256"):
        SparkSilverTransformer(spark).transform([record])


def test_spark_transformer_rejects_duplicate_record_ids(spark):
    with pytest.raises(SparkRecordContractError, match="duplicate record_id"):
        SparkSilverTransformer(spark).transform(
            [make_silver("record-001"), make_silver("record-001", text="different")]
        )


def test_partitioned_parquet_round_trip_and_schema_validation(spark, tmp_path):
    records = [
        make_silver("record-001", timestamp="2026-11-20T10:00:00+00:00"),
        make_silver(
            "record-002",
            source_id="source-002",
            text="second sample",
            timestamp="2026-11-21T11:30:00+00:00",
        ),
    ]
    transformed = SparkSilverTransformer(spark).transform(records)
    dataset_path = tmp_path / "silver-parquet"
    store = ParquetDatasetStore()

    store.write(transformed, dataset_path)
    restored = store.read(spark, dataset_path)
    store.validate(restored, dataset_path)

    assert restored.count() == 2
    assert {row.record_id for row in restored.collect()} == {"record-001", "record-002"}
    assert restored.schema["ingestion_date"].dataType == PARQUET_SCHEMA["ingestion_date"].dataType
    assert (dataset_path / "ingestion_date=2026-11-20").is_dir()
    assert (dataset_path / "ingestion_date=2026-11-21").is_dir()


def test_parquet_overwrite_is_repeatable(spark, tmp_path):
    records = [
        make_silver("record-001"),
        make_silver("record-002", text="another record"),
    ]
    transformer = SparkSilverTransformer(spark)
    store = ParquetDatasetStore()
    dataset_path = tmp_path / "repeatable-parquet"

    first = transformer.transform(records)
    store.write(first, dataset_path, mode="overwrite")
    first_rows = sorted(
        (row.asDict() for row in store.read(spark, dataset_path).collect()),
        key=lambda row: row["record_id"],
    )

    second = transformer.transform(records)
    store.write(second, dataset_path, mode="overwrite")
    second_frame = store.read(spark, dataset_path)
    second_rows = sorted(
        (row.asDict() for row in second_frame.collect()), key=lambda row: row["record_id"]
    )

    store.validate(second_frame, dataset_path)
    assert first_rows == second_rows
    assert second_frame.count() == 2


def test_parquet_validation_rejects_wrong_schema(spark, tmp_path):
    dataset_path = tmp_path / "wrong-schema"
    dataset_path.mkdir()
    wrong = spark.createDataFrame([(1,)], ["unexpected"])

    with pytest.raises(ParquetDatasetValidationError, match="schema mismatch"):
        ParquetDatasetStore().validate(wrong, dataset_path)
