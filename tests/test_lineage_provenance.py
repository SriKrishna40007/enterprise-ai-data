from types import SimpleNamespace

import pytest

from enterprise_ai_data.grounding import GroundedAnswerService
from enterprise_ai_data.lakehouse import LakehousePipeline, LakehousePromotionError


def test_answer_context_preserves_all_source_versions():
    chunk = SimpleNamespace(
        source_id="finance",
        record_id="record-001",
        chunk_id="chunk-001",
        text="Revenue increased.",
        section_heading="Results",
        content_sha256="a" * 64,
        parser_version="parser-2",
        contract_version="contract-3",
        chunking_version="chunker-4",
    )
    service = GroundedAnswerService(provider=None)
    _, available, _ = service._prepare_context(SimpleNamespace(results=[chunk]))
    citation = available["chunk-001"]

    assert citation.source_id == "finance"
    assert citation.record_id == "record-001"
    assert citation.content_sha256 == "a" * 64
    assert citation.parser_version == "parser-2"
    assert citation.contract_version == "contract-3"
    assert citation.chunking_version == "chunker-4"


def _bronze(record_id, digest):
    return SimpleNamespace(
        record_id=record_id,
        source_id="finance",
        content_sha256=digest,
        parser_version="parser-1",
        contract_version="contract-1",
        ingested_at_utc="2026-11-21T10:00:00+00:00",
    )


def _silver(record_id, digest):
    return SimpleNamespace(
        record_id=record_id,
        source_id="finance",
        bronze_sha256=digest,
        normalized_sha256="b" * 64,
        parser_version="parser-1",
        contract_version="contract-1",
        transformation_version="transform-1",
        ingested_at_utc="2026-11-21T10:00:00+00:00",
    )


def _manifest(bronze, lineage, silver_count, duplicate_count, gold_count):
    return {
        "bronze_records": [
            {
                "record_id": item.record_id,
                "source_id": item.source_id,
                "content_sha256": item.content_sha256,
                "parser_version": item.parser_version,
                "contract_version": item.contract_version,
                "ingested_at_utc": item.ingested_at_utc,
            }
            for item in bronze
        ],
        "lineage": lineage,
        "silver_count": silver_count,
        "duplicate_count": duplicate_count,
        "gold_count": gold_count,
    }


def test_lineage_reconstructs_promoted_and_deduplicated_records():
    bronze = [_bronze("record-001", "a" * 64), _bronze("record-002", "c" * 64)]
    silver = (_silver("record-001", "a" * 64),)
    lineage = LakehousePipeline._build_lineage(bronze, silver, duplicate_count=1)

    assert [item["outcome"] for item in lineage["bronze_to_silver"]] == ["promoted", "deduplicated"]
    assert lineage["bronze_to_silver"][1]["silver_record_id"] is None
    assert lineage["silver_to_gold"] == [
        {
            "ingestion_date": "2026-11-21",
            "source_id": "finance",
            "silver_record_ids": ["record-001"],
        }
    ]
    LakehousePipeline._validate_manifest_lineage(_manifest(bronze, lineage, 1, 1, 1))


def test_lineage_rejects_bronze_silver_provenance_mismatch():
    bronze = [_bronze("record-001", "a" * 64)]
    silver = (_silver("record-001", "c" * 64),)
    with pytest.raises(LakehousePromotionError, match="provenance mismatch"):
        LakehousePipeline._build_lineage(bronze, silver, duplicate_count=0)


def test_lineage_validation_rejects_missing_gold_mapping():
    bronze = [_bronze("record-001", "a" * 64)]
    silver = (_silver("record-001", "a" * 64),)
    lineage = LakehousePipeline._build_lineage(bronze, silver, duplicate_count=0)
    lineage["silver_to_gold"] = []
    with pytest.raises(LakehousePromotionError, match="does not cover every Silver"):
        LakehousePipeline._validate_manifest_lineage(_manifest(bronze, lineage, 1, 0, 0))


def test_lineage_validation_rejects_tampered_bronze_checksum():
    bronze = [_bronze("record-001", "a" * 64)]
    silver = (_silver("record-001", "a" * 64),)
    lineage = LakehousePipeline._build_lineage(bronze, silver, duplicate_count=0)
    lineage["bronze_to_silver"][0]["bronze_sha256"] = "f" * 64
    with pytest.raises(LakehousePromotionError, match="checksum lineage mismatch"):
        LakehousePipeline._validate_manifest_lineage(_manifest(bronze, lineage, 1, 0, 1))
