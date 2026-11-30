"""End-to-end tests for the B20 local lakehouse pipeline."""

import json
from pathlib import Path

import pytest

from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.lakehouse import (
    LakehousePipeline,
    LakehousePromotionError,
)
from enterprise_ai_data.spark_transformations import create_local_spark


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    warehouse = tmp_path_factory.mktemp("b20-spark-warehouse")
    session = create_local_spark(
        app_name="enterprise-ai-data-b20-tests",
        warehouse_dir=warehouse,
        master="local[2]",
    )
    yield session
    session.stop()


@pytest.fixture
def ingestion(tmp_path):
    return DocumentIngestionService(tmp_path / "source-data")


def add_document(
    ingestion,
    source_id: str,
    record_id: str,
    content: bytes,
):
    return ingestion.ingest_bytes(
        source_id=source_id,
        filename=f"{record_id}.txt",
        content=content,
        declared_media_type="text/plain",
        record_id=record_id,
    )


def test_end_to_end_bronze_silver_gold_promotion(
    tmp_path,
    ingestion,
    spark,
):
    first = add_document(
        ingestion,
        "finance",
        "record-001",
        b"Revenue increased by ten percent.",
    )
    second = add_document(
        ingestion,
        "operations",
        "record-002",
        b"Operations completed the monthly review.",
    )

    original_bronze = {
        first.record_id: Path(first.bronze_path).read_bytes(),
        second.record_id: Path(second.bronze_path).read_bytes(),
    }

    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")
    result = pipeline.run(spark)

    assert result.status == "published"
    assert result.input_count == 2
    assert result.silver_count == 2
    assert result.gold_count == 2
    assert result.duplicate_count == 0

    pointer = pipeline.current_run()
    assert pointer["run_id"] == result.run_id

    manifest = json.loads(Path(result.manifest_path).read_text())
    assert manifest["status"] == "validated"
    assert manifest["rejected_count"] == 0
    assert len(manifest["bronze_records"]) == 2

    silver = pipeline.parquet.read(spark, result.silver_path)
    assert silver.count() == 2
    assert {row.source_id for row in silver.select("source_id").collect()} == {
        "finance",
        "operations",
    }

    gold = spark.read.parquet(result.gold_path)
    assert gold.count() == 2
    assert {row.source_id for row in gold.select("source_id").collect()} == {
        "finance",
        "operations",
    }

    # Bronze source bytes must remain unchanged.
    assert Path(first.bronze_path).read_bytes() == original_bronze[first.record_id]
    assert Path(second.bronze_path).read_bytes() == original_bronze[second.record_id]


def test_repeatable_run_reuses_same_validated_run(
    tmp_path,
    ingestion,
    spark,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"Quarterly finance report.",
    )
    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")

    first = pipeline.run(spark)
    second = pipeline.run(spark)

    assert first.run_id == second.run_id
    assert first.silver_count == second.silver_count
    assert first.gold_count == second.gold_count
    assert pipeline.current_run()["run_id"] == first.run_id
    assert len(list((tmp_path / "lakehouse" / "runs").iterdir())) == 1


def test_source_scoped_duplicates_are_counted(
    tmp_path,
    ingestion,
    spark,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"Identical source content.",
    )
    add_document(
        ingestion,
        "finance",
        "record-002",
        b"Identical source content.",
    )

    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")
    result = pipeline.run(spark)

    assert result.input_count == 2
    assert result.silver_count == 1
    assert result.duplicate_count == 1
    assert result.gold_count == 1


def test_bronze_checksum_mismatch_blocks_publication(
    tmp_path,
    ingestion,
    spark,
):
    record = add_document(
        ingestion,
        "finance",
        "record-001",
        b"Original immutable source.",
    )
    Path(record.bronze_path).write_bytes(b"Tampered source content.")

    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")

    with pytest.raises(LakehousePromotionError, match="checksum mismatch"):
        pipeline.run(spark)

    assert not pipeline.current_path.exists()
    assert list(pipeline.runs_dir.iterdir()) == []


def test_no_eligible_bronze_records_blocks_promotion(
    tmp_path,
    ingestion,
    spark,
):
    ingestion.ingest_bytes(
        source_id="finance",
        filename="unsupported.pdf",
        content=b"%PDF-1.7",
        record_id="rejected-001",
    )

    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")

    with pytest.raises(LakehousePromotionError, match="No eligible Bronze"):
        pipeline.run(spark)

    assert not pipeline.current_path.exists()


def test_failed_run_does_not_replace_previous_current_pointer(
    tmp_path,
    ingestion,
    spark,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"First valid version.",
    )
    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")

    first = pipeline.run(spark)
    original_pointer = pipeline.current_path.read_bytes()

    # Introduce a new ingestion record but corrupt its Bronze payload.
    second = add_document(
        ingestion,
        "finance",
        "record-002",
        b"Second version.",
    )
    Path(second.bronze_path).write_bytes(b"Corrupted second version.")

    with pytest.raises(LakehousePromotionError, match="checksum mismatch"):
        pipeline.run(spark)

    assert pipeline.current_path.read_bytes() == original_pointer
    assert pipeline.current_run()["run_id"] == first.run_id


def test_rejected_ingestion_records_are_reconciled_and_change_run_id(
    tmp_path,
    ingestion,
    spark,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"Valid finance report.",
    )
    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")

    first = pipeline.run(spark)
    assert first.input_count == 1

    ingestion.ingest_bytes(
        source_id="finance",
        filename="unsupported.pdf",
        content=b"%PDF-1.7",
        record_id="rejected-002",
    )

    second = pipeline.run(spark)

    assert second.run_id != first.run_id
    assert second.input_count == 2
    assert second.eligible_bronze_count == 1
    assert second.excluded_bronze_count == 1
    assert second.rejected_count == 1
    assert second.silver_count == 1

    manifest = json.loads(Path(second.manifest_path).read_text())
    assert manifest["input_count"] == 2
    assert manifest["eligible_bronze_count"] == 1
    assert manifest["excluded_bronze_count"] == 1
    assert manifest["valid_bronze_count"] == 1
    assert manifest["transformation_rejected_count"] == 0
    assert manifest["rejected_count"] == 1
    assert pipeline.current_run()["run_id"] == second.run_id


@pytest.mark.parametrize(
    "pointer_change",
    [
        {"run_id": "../outside"},
        {"run_path": "runs/../outside"},
        {"lakehouse_contract_version": "999"},
    ],
)
def test_current_run_rejects_tampered_pointer(
    tmp_path,
    ingestion,
    spark,
    pointer_change,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"Valid finance report.",
    )
    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")
    pipeline.run(spark)

    pointer = json.loads(pipeline.current_path.read_text())
    pointer.update(pointer_change)
    pipeline.current_path.write_text(json.dumps(pointer), encoding="utf-8")

    with pytest.raises(LakehousePromotionError):
        pipeline.current_run()


def test_current_run_rejects_manifest_count_tampering(
    tmp_path,
    ingestion,
    spark,
):
    add_document(
        ingestion,
        "finance",
        "record-001",
        b"Valid finance report.",
    )
    pipeline = LakehousePipeline(ingestion, tmp_path / "lakehouse")
    result = pipeline.run(spark)

    manifest_path = Path(result.manifest_path)
    manifest = json.loads(manifest_path.read_text())
    manifest["input_count"] = 99
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(LakehousePromotionError, match="does not reconcile"):
        pipeline.current_run()
