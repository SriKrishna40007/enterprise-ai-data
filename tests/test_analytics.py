"""Tests for validated Gold analytics and HTML reporting."""

import json
from pathlib import Path

import duckdb
import pytest

from enterprise_ai_data.analytics import (
    AnalyticsError,
    GoldAnalyticsService,
    render_html,
)
from enterprise_ai_data.lakehouse import LAKEHOUSE_CONTRACT_VERSION


@pytest.fixture
def published_lakehouse(tmp_path: Path) -> Path:
    run_id = "a" * 24
    run_dir = tmp_path / "runs" / run_id
    gold_dir = run_dir / "gold"
    gold_dir.mkdir(parents=True)

    parquet_path = gold_dir / "part-000.parquet"
    connection = duckdb.connect(":memory:")
    connection.execute(
        """
        COPY (
            SELECT
                DATE '2026-11-20' AS ingestion_date,
                'source-a' AS source_id,
                2::BIGINT AS record_count,
                100::BIGINT AS total_word_count,
                50.0::DOUBLE AS average_word_count,
                2::BIGINT AS distinct_content_count
            UNION ALL
            SELECT
                DATE '2026-11-21',
                'source-b',
                3::BIGINT,
                 ninety::BIGINT,
                30.0::DOUBLE,
                2::BIGINT
        ) TO ? (FORMAT PARQUET)
        """.replace("ninety", "90"),
        [str(parquet_path)],
    )
    connection.close()

    manifest = {
        "run_id": run_id,
        "status": "validated",
        "lakehouse_contract_version": LAKEHOUSE_CONTRACT_VERSION,
        "gold_count": 2,
        "silver_count": 5,
        "rejected_count": 1,
        "duplicate_count": 1,
        "excluded_bronze_count": 0,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    pointer = {
        "run_id": run_id,
        "run_path": f"runs/{run_id}",
        "lakehouse_contract_version": LAKEHOUSE_CONTRACT_VERSION,
    }
    (tmp_path / "current.json").write_text(json.dumps(pointer), encoding="utf-8")
    return tmp_path


def test_analytics_calculates_weighted_metrics(published_lakehouse: Path) -> None:
    report = GoldAnalyticsService(published_lakehouse).build_report()

    metrics = report["metrics"]
    assert metrics["gold_group_count"] == 2
    assert metrics["total_documents"] == 5
    assert metrics["total_words"] == 190
    assert metrics["weighted_average_words_per_document"] == 38.0
    assert metrics["summed_group_distinct_content_count"] == 4
    assert metrics["distinct_sources"] == 2
    assert metrics["first_ingestion_date"] == "2026-11-20"
    assert metrics["last_ingestion_date"] == "2026-11-21"


def test_analytics_includes_daily_and_source_breakdowns(
    published_lakehouse: Path,
) -> None:
    report = GoldAnalyticsService(published_lakehouse).build_report()

    assert len(report["daily_breakdown"]) == 2
    assert report["source_breakdown"][0]["source_id"] == "source-a"
    assert report["source_breakdown"][1]["document_count"] == 3


def test_freshness_is_unknown_without_manifest_timestamp(
    published_lakehouse: Path,
) -> None:
    report = GoldAnalyticsService(published_lakehouse).build_report()

    assert report["freshness"]["status"] == "unknown"
    assert "timestamp" in report["freshness"]["reason"]


def test_manifest_gold_count_mismatch_is_rejected(
    published_lakehouse: Path,
) -> None:
    manifest_path = next(published_lakehouse.glob("runs/*/manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["gold_count"] = 99
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AnalyticsError, match="Gold row count"):
        GoldAnalyticsService(published_lakehouse).build_report()


def test_invalid_pointer_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "current.json").write_text(
        json.dumps({"run_id": "../outside", "run_path": "../outside"}),
        encoding="utf-8",
    )

    with pytest.raises(AnalyticsError, match="invalid run ID"):
        GoldAnalyticsService(tmp_path).build_report()


def test_invalid_manifest_count_is_rejected(published_lakehouse: Path) -> None:
    manifest_path = next(published_lakehouse.glob("runs/*/manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["rejected_count"] = -1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(AnalyticsError, match="rejected_count"):
        GoldAnalyticsService(published_lakehouse).build_report()


def test_html_dashboard_escapes_untrusted_values() -> None:
    report = {
        "run_id": "<script>alert(1)</script>",
        "contract_version": "1.2",
        "metrics": {
            "total_documents": 1,
            "total_words": 10,
            "weighted_average_words_per_document": 10.0,
            "gold_group_count": 1,
            "distinct_sources": 1,
            "summed_group_distinct_content_count": 1,
        },
        "quality": {
            "status": "validated",
            "count_reconciliation": "passed",
            "rejected_count": 0,
            "duplicate_count": 0,
        },
        "freshness": {"status": "unknown", "reason": "No timestamp."},
        "daily_breakdown": [],
        "source_breakdown": [{"source_id": "<img src=x>", "document_count": 1, "word_count": 10}],
        "limitations": ["<script>bad()</script>"],
    }

    rendered = render_html(report)
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;img src=x&gt;" in rendered


def test_missing_current_pointer_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(AnalyticsError, match="current.json"):
        GoldAnalyticsService(tmp_path).build_report()
