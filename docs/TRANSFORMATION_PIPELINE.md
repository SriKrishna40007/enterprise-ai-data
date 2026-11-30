# B18 — Python and SQL Transformation Pipeline

## Purpose

B18 transforms validated, immutable B05 Bronze ingestion records into
deterministic, typed Silver records. Processing is local and uses Python and
DuckDB; it does not require a cloud service.

## Dependencies

- Python 3.13.
- DuckDB (`duckdb>=1.4,<2`), embedded and in-process.
- pytest and Ruff for development validation.

DuckDB runs against an in-memory database for each transformation call.
The pipeline does not modify Bronze source files or the ingestion database.

## Typed contracts

`BronzeRecord` requires the ingestion record ID, source ID, original filename,
content SHA-256, ingestion timestamp, parser and contract versions, eligible
ingestion status, and extracted text. Invalid or missing values are rejected.

`SilverRecord` preserves source and Bronze lineage while adding canonical
normalized text, its SHA-256 digest, word count and transformation version.

## Execution order

1. Materialize the input iterable so every supplied record is counted.
2. Validate each record against the Bronze contract.
3. Normalize Unicode to NFC, remove a leading BOM and normalize line endings
   in Python. Empty normalized text and repeated record IDs are rejected.
4. Load valid records into a typed DuckDB staging table using parameterized
   inserts.
5. SQL collapses whitespace, computes the normalized SHA-256 digest and
   ranks records by `(source_id, normalized_sha256)`.
6. Keep the deterministic first record per source/content pair, ordered by
   ingestion timestamp and record ID.
7. Materialize typed Silver records and reconcile counts.

## Count reconciliation

Every run reports:

- `input_count`: all supplied input records.
- `valid_count`: records accepted by the Python contract and normalization.
- `rejected_count`: invalid records, including repeated record IDs.
- `output_count`: unique canonical Silver records.
- `duplicate_count`: valid records removed by source-scoped SQL deduplication.

The result contract enforces both equations:

`input_count = valid_count + rejected_count`

`valid_count = output_count + duplicate_count`

A count mismatch raises `TransformationCountError`.

## Deduplication scope and limitations

Deduplication is scoped to a source ID and canonical normalized text digest.
Identical content from different sources is retained. The earliest
`ingested_at_utc`, then `record_id`, wins within a source/content group.
This is deterministic for a fixed input set.

The current B18 pipeline returns typed Silver records in memory. It does not
persist a Silver lakehouse table; persistent Bronze/Silver/Gold storage and
Parquet processing belong to subsequent milestones. Semantic equivalence,
entity resolution and cross-source deduplication are not claimed.

## Running tests

From the repository root with the project virtual environment activated:

```bash
python -m pytest tests/test_transformations.py -q
python -m ruff check src/enterprise_ai_data/transformations.py tests/test_transformations.py
python -m ruff format --check src/enterprise_ai_data/transformations.py tests/test_transformations.py
```
