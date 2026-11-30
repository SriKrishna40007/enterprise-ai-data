"""Validated Gold-layer analytics and reproducible HTML reporting."""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Any

import duckdb

from enterprise_ai_data.lakehouse import LAKEHOUSE_CONTRACT_VERSION

_RUN_ID_PATTERN = re.compile(r"^[0-9a-f]{24}$")


class AnalyticsError(ValueError):
    """Raised when the published lakehouse cannot support trusted analytics."""


class GoldAnalyticsService:
    """Read validated Gold Parquet data and produce business analytics."""

    def __init__(self, lakehouse_dir: Path | str) -> None:
        self.root = Path(lakehouse_dir).resolve()

    def build_report(self) -> dict[str, Any]:
        """Validate the current run and calculate reproducible Gold metrics."""
        pointer_path = self.root / "current.json"
        if not pointer_path.is_file():
            raise AnalyticsError("No published lakehouse current.json was found.")

        try:
            pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AnalyticsError("The current lakehouse pointer is invalid.") from exc

        run_id = pointer.get("run_id")
        if not isinstance(run_id, str) or not _RUN_ID_PATTERN.fullmatch(run_id):
            raise AnalyticsError("The current pointer contains an invalid run ID.")

        expected_relative = f"runs/{run_id}"
        if pointer.get("run_path") != expected_relative:
            raise AnalyticsError("The current pointer contains an invalid run path.")

        if pointer.get("lakehouse_contract_version") != LAKEHOUSE_CONTRACT_VERSION:
            raise AnalyticsError("The current pointer uses an unsupported contract.")

        runs_root = (self.root / "runs").resolve()
        run_dir = (self.root / expected_relative).resolve()
        if run_dir.parent != runs_root or not run_dir.is_dir():
            raise AnalyticsError("The published run directory is missing or unsafe.")

        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise AnalyticsError("The published run manifest is missing.")

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AnalyticsError("The published run manifest is invalid.") from exc

        self._validate_manifest(manifest, run_id)

        gold_dir = (run_dir / "gold").resolve()
        if gold_dir.parent != run_dir or not gold_dir.is_dir():
            raise AnalyticsError("The published Gold dataset is missing or unsafe.")

        parquet_files = sorted(gold_dir.rglob("*.parquet"))
        if not parquet_files and manifest["gold_count"] != 0:
            raise AnalyticsError("Gold Parquet files are missing.")

        aggregate = self._aggregate(parquet_files)
        if aggregate["gold_group_count"] != manifest["gold_count"]:
            raise AnalyticsError("Gold row count does not match the run manifest.")

        if aggregate["total_documents"] != manifest["silver_count"]:
            raise AnalyticsError("Gold document total does not match Silver count.")

        return {
            "run_id": run_id,
            "contract_version": LAKEHOUSE_CONTRACT_VERSION,
            "metrics": aggregate,
            "quality": {
                "status": "validated",
                "manifest_gold_count": manifest["gold_count"],
                "manifest_silver_count": manifest["silver_count"],
                "rejected_count": manifest["rejected_count"],
                "duplicate_count": manifest["duplicate_count"],
                "excluded_bronze_count": manifest["excluded_bronze_count"],
                "count_reconciliation": "passed",
            },
            "freshness": {
                "status": "unknown",
                "reason": (
                    "The current lakehouse manifest does not contain a publication timestamp."
                ),
            },
            "daily_breakdown": aggregate.pop("daily_breakdown"),
            "source_breakdown": aggregate.pop("source_breakdown"),
            "limitations": [
                "Metrics describe the currently published, validated Gold run.",
                "Average word count is weighted by document count.",
                (
                    "Distinct content is summed across source/date groups; "
                    "it is not a global distinct-content count."
                ),
                "Freshness cannot be calculated without a publication timestamp.",
            ],
        }

    @staticmethod
    def _validate_manifest(manifest: Any, run_id: str) -> None:
        if not isinstance(manifest, dict):
            raise AnalyticsError("The run manifest must be a JSON object.")

        if (
            manifest.get("run_id") != run_id
            or manifest.get("status") != "validated"
            or manifest.get("lakehouse_contract_version") != LAKEHOUSE_CONTRACT_VERSION
        ):
            raise AnalyticsError("The run manifest is not a validated current run.")

        count_fields = (
            "gold_count",
            "silver_count",
            "rejected_count",
            "duplicate_count",
            "excluded_bronze_count",
        )
        for field in count_fields:
            value = manifest.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise AnalyticsError(f"Manifest count {field!r} is invalid.")

    @staticmethod
    def _aggregate(parquet_files: list[Path]) -> dict[str, Any]:
        if not parquet_files:
            return {
                "gold_group_count": 0,
                "total_documents": 0,
                "total_words": 0,
                "weighted_average_words_per_document": 0.0,
                "summed_group_distinct_content_count": 0,
                "distinct_sources": 0,
                "first_ingestion_date": None,
                "last_ingestion_date": None,
                "daily_breakdown": [],
                "source_breakdown": [],
            }

        connection = duckdb.connect(":memory:")
        try:
            paths = [str(path) for path in parquet_files]
            row = connection.execute(
                """
                SELECT
                    COUNT(*) AS gold_group_count,
                    COALESCE(SUM(record_count), 0) AS total_documents,
                    COALESCE(SUM(total_word_count), 0) AS total_words,
                    COALESCE(SUM(distinct_content_count), 0)
                        AS summed_group_distinct_content_count,
                    COUNT(DISTINCT source_id) AS distinct_sources,
                    CAST(MIN(ingestion_date) AS VARCHAR) AS first_ingestion_date,
                    CAST(MAX(ingestion_date) AS VARCHAR) AS last_ingestion_date
                FROM read_parquet(?, union_by_name = true)
                """,
                [paths],
            ).fetchone()

            daily_rows = connection.execute(
                """
                SELECT
                    CAST(ingestion_date AS VARCHAR) AS ingestion_date,
                    SUM(record_count) AS document_count,
                    SUM(total_word_count) AS word_count
                FROM read_parquet(?, union_by_name = true)
                GROUP BY ingestion_date
                ORDER BY ingestion_date
                """,
                [paths],
            ).fetchall()

            source_rows = connection.execute(
                """
                SELECT
                    source_id,
                    SUM(record_count) AS document_count,
                    SUM(total_word_count) AS word_count
                FROM read_parquet(?, union_by_name = true)
                GROUP BY source_id
                ORDER BY source_id
                """,
                [paths],
            ).fetchall()
        except duckdb.Error as exc:
            raise AnalyticsError("Gold Parquet analytics query failed.") from exc
        finally:
            connection.close()

        group_count, documents, words, distinct_sum, sources, first, last = row
        return {
            "gold_group_count": int(group_count),
            "total_documents": int(documents),
            "total_words": int(words),
            "weighted_average_words_per_document": (
                round(words / documents, 2) if documents else 0.0
            ),
            "summed_group_distinct_content_count": int(distinct_sum),
            "distinct_sources": int(sources),
            "first_ingestion_date": first,
            "last_ingestion_date": last,
            "daily_breakdown": [
                {
                    "ingestion_date": date,
                    "document_count": int(count),
                    "word_count": int(word_count),
                }
                for date, count, word_count in daily_rows
            ],
            "source_breakdown": [
                {
                    "source_id": source,
                    "document_count": int(count),
                    "word_count": int(word_count),
                }
                for source, count, word_count in source_rows
            ],
        }


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained HTML dashboard without external assets."""
    metrics = report["metrics"]
    quality = report["quality"]

    cards = {
        "Documents": metrics["total_documents"],
        "Words": metrics["total_words"],
        "Weighted average words/document": (metrics["weighted_average_words_per_document"]),
        "Gold groups": metrics["gold_group_count"],
        "Distinct sources": metrics["distinct_sources"],
        "Rejected records": quality["rejected_count"],
        "Duplicate records": quality["duplicate_count"],
        "Summed group distinct-content count": (metrics["summed_group_distinct_content_count"]),
    }

    metric_html = "".join(
        "<article class='metric'><h2>"
        + html.escape(label)
        + "</h2><p>"
        + html.escape(str(value))
        + "</p></article>"
        for label, value in cards.items()
    )

    def table(headers: list[str], rows: list[list[Any]]) -> str:
        head = "".join(f"<th>{html.escape(item)}</th>" for item in headers)
        body = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in row) + "</tr>"
            for row in rows
        )
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

    daily = table(
        ["Ingestion date", "Documents", "Words"],
        [
            [item["ingestion_date"], item["document_count"], item["word_count"]]
            for item in report["daily_breakdown"]
        ],
    )
    sources = table(
        ["Source", "Documents", "Words"],
        [
            [item["source_id"], item["document_count"], item["word_count"]]
            for item in report["source_breakdown"]
        ],
    )

    limitations = "".join(f"<li>{html.escape(item)}</li>" for item in report["limitations"])

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gold Analytics Dashboard</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem auto;
       padding: 0 1rem; max-width: 1100px; color: #202938; }}
.metrics {{ display: grid; grid-template-columns: repeat(auto-fit,
          minmax(190px, 1fr)); gap: 1rem; }}
.metric {{ border: 1px solid #d6dce5; border-radius: 10px; padding: 1rem; }}
.metric h2 {{ font-size: .9rem; font-weight: 600; }}
.metric p {{ font-size: 1.7rem; font-weight: 700; margin-bottom: 0; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 2rem; }}
th, td {{ text-align: left; padding: .65rem; border-bottom: 1px solid #d6dce5; }}
th {{ background: #f1f4f8; }}
.status {{ padding: .7rem; border-left: 4px solid #64748b;
           background: #f1f4f8; }}
</style>
</head>
<body>
<h1>Gold Analytics Dashboard</h1>
<p>Validated run: <code>{html.escape(report["run_id"])}</code></p>
<p>Lakehouse contract: {html.escape(report["contract_version"])}</p>
<section class="metrics">{metric_html}</section>
<h2>Data quality</h2>
<p class="status">Status: {html.escape(quality["status"])}.
Count reconciliation: {html.escape(quality["count_reconciliation"])}.</p>
<h2>Data freshness</h2>
<p class="status">Status: {html.escape(report["freshness"]["status"])}.
{html.escape(report["freshness"]["reason"])}</p>
<h2>Daily analytics</h2>
{daily}
<h2>Source analytics</h2>
{sources}
<h2>Metric definitions and limitations</h2>
<ul>{limitations}</ul>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a validated Gold analytics HTML dashboard."
    )
    parser.add_argument("--lakehouse-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    report = GoldAnalyticsService(args.lakehouse_dir).build_report()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(report), encoding="utf-8")
    print(f"Analytics dashboard written to: {output}")


if __name__ == "__main__":
    main()
