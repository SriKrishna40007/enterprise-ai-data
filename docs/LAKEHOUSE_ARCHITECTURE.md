# B20 — Bronze, Silver and Gold Lakehouse

## Purpose

B20 establishes a local-first, reproducible lakehouse using the existing
document ingestion, Python/DuckDB transformation and PySpark/Parquet layers.

The pipeline does not require cloud storage or paid services.

## Layer responsibilities

### Bronze — immutable source data

The existing `DocumentIngestionService` remains the Bronze system of record.

It stores original document bytes under the configured Bronze directory and
persists ingestion metadata in SQLite, including:

- Record and source identifiers.
- Original filename and detected media type.
- Original file size and SHA-256 checksum.
- UTC ingestion timestamp.
- Parser and contract versions.
- Ingestion status and Bronze storage path.

B20 reads the original bytes and verifies their checksum and size before
promotion. It does not rewrite or normalize Bronze files.

### Silver — validated and standardized records

The existing B18 `TransformationPipeline` validates Bronze records, normalizes
text, computes canonical hashes and performs source-scoped deduplication.

The B20 pipeline then uses `SparkSilverTransformer` to create the typed Spark
DataFrame and `ParquetDatasetStore` to persist partitioned Parquet datasets.

Silver retains source IDs, record IDs, original filenames, Bronze hashes,
normalized hashes, ingestion timestamps and parser/contract versions.

### Gold — curated analytics

Gold aggregates validated Silver records by ingestion date and source.

The current Gold contract contains:

| Field | Meaning |
|---|---|
| `ingestion_date` | UTC-derived ingestion date |
| `source_id` | Source identifier |
| `record_count` | Number of distinct Silver records |
| `total_word_count` | Total words across the records |
| `average_word_count` | Average words per record |
| `distinct_content_count` | Distinct normalized content hashes |

Gold is stored as partitioned Parquet, using `ingestion_date` as the partition
column.

## Storage layout

The caller supplies a lakehouse output directory. The pipeline creates:

```text
lakehouse/
    current.json
    runs/
        <run-id>/
            manifest.json
            silver/
                ingestion_date=<date>/
                    *.parquet
            gold/
                ingestion_date=<date>/
                    *.parquet
    .staging/
```

Bronze remains in the existing ingestion storage directory. It is not copied
or modified by the lakehouse pipeline.

## Promotion and validation

Promotion follows these gates:

1. Select only accepted, changed and duplicate Bronze ingestion records.
2. Verify that every Bronze path resolves inside the configured Bronze root.
3. Verify raw file size and SHA-256 checksum.
4. Decode source bytes as strict UTF-8 and validate the B18 Bronze contract.
5. Run the existing Python/DuckDB transformation pipeline.
6. Block Silver promotion if any eligible input is rejected.
7. Persist Silver Parquet and validate its schema, required values and physical
   partition directories.
8. Build Gold aggregates from the persisted Silver dataset.
9. Validate Gold schema, nullability, aggregate values and partition layout.
10. Write the run manifest and publish the complete run directory.
11. Atomically replace `current.json` only after all preceding checks succeed.

A failed run does not update the current pointer. Existing published runs are
not overwritten. A repeated input manifest produces the same run identifier;
an existing run is validated before it is reused.

## Reproducibility and lineage

The run identifier is derived from the sorted Bronze record identities,
source IDs, content checksums, ingestion timestamps and parser/contract
versions, together with the lakehouse and transformation contract versions.

The manifest records the source metadata, layer versions, output counts and
Spark schemas. The original Bronze bytes remain the provenance authority.

## Runtime requirements

- Python 3.13.
- Java 17 or newer.
- PySpark 4.3.0.
- DuckDB 1.x.
- Local filesystem with write access to the supplied output directory.
- Windows Hadoop native prerequisites described in `PYSPARK_PARQUET.md`
  when running local Spark on Windows.

## Example execution

```python
from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.lakehouse import LakehousePipeline
from enterprise_ai_data.spark_transformations import create_local_spark

ingestion = DocumentIngestionService("D:/local-data/source")
spark = create_local_spark(
    app_name="enterprise-ai-data-lakehouse",
    warehouse_dir="D:/local-data/spark-warehouse",
)

try:
    pipeline = LakehousePipeline(
        ingestion,
        "D:/local-data/lakehouse",
    )
    result = pipeline.run(spark)
    print(result)
    print(pipeline.current_run())
finally:
    spark.stop()
```

## Validation commands

Run from the repository root with the project virtual environment activated
and the local Spark prerequisites configured:

```bash
python -m pytest tests/test_lakehouse.py -q
python -m ruff check src/enterprise_ai_data/lakehouse.py tests/test_lakehouse.py
python -m ruff format --check src/enterprise_ai_data/lakehouse.py tests/test_lakehouse.py
```

The full Project B test suite and repository-wide quality checks remain required
before B20 can be accepted.
