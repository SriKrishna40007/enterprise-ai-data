# B25 — Analytics and Dashboards

## Purpose

Provide a reproducible reporting interface over the currently published,
validated Gold dataset. Analytics use DuckDB to query existing Parquet files.
Generating a report does not require starting a Spark session.

## Data source and validation

The service reads `current.json`, validates its run ID, relative run path and
lakehouse contract version, then validates the corresponding `manifest.json`.
Only the published run marked `validated` is eligible for reporting.

Gold Parquet files are read from `runs/<run_id>/gold`. The analytics service
compares the number of Parquet Gold groups with manifest `gold_count`, and
compares the sum of Gold `record_count` with manifest `silver_count`.
A mismatch prevents report generation.

## Curated business metrics

| Metric | Definition |
|---|---|
| Total documents | Sum of Gold `record_count` |
| Total words | Sum of Gold `total_word_count` |
| Weighted average words/document | Total words divided by total documents |
| Gold groups | Number of Gold source/date aggregate rows |
| Distinct sources | Number of distinct Gold `source_id` values |
| Summed group distinct-content count | Sum of Gold `distinct_content_count` |
| Rejected records | `rejected_count` from the validated run manifest |
| Duplicate records | `duplicate_count` from the validated run manifest |

The distinct-content metric is a sum of source/date group-level distinct
counts. It is not a globally deduplicated count across all sources and dates.

## Dashboard and reproducibility

Run from the Project B repository:

```bash
python -m enterprise_ai_data.analytics \
  --lakehouse-dir ./data/lakehouse \
  --output ./reports/gold-analytics.html
```
