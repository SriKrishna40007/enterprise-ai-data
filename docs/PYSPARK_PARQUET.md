# B19 — Local PySpark and Parquet Processing

## Purpose

B19 adds an optional local Spark execution engine for processing B18 Silver
records and persisting partitioned Parquet datasets. It complements B18 and
does not replace the Python and DuckDB transformation pipeline.

All processing can run locally. No cloud account or paid service is required.

## Runtime requirements

- Python 3.13 and the project virtual environment.
- Java Development Kit 17 or newer.
- PySpark 4.3.0, pinned as the optional `spark` project extra.
- Sufficient local disk space for Spark temporary files and Parquet output.

## Installation

Activate the virtual environment in Git Bash:

```bash
source .venv/Scripts/activate
python -m pip install "pyspark==4.3.0"
```

## Windows native Hadoop prerequisite

Some local Hadoop filesystem operations on Windows require native Hadoop
helpers. When required, configure a compatible Hadoop installation containing
`winutils.exe`, `hadoop.dll` and `hdfs.dll`.

Example Git Bash configuration:

```bash
export HADOOP_HOME="D:/tools/hadoop-3.5.0-native/hadoop-3.5.0"
export PATH="$HADOOP_HOME/bin:$PATH"
```

The `create_local_spark()` helper configures the JVM native-library search path from `HADOOP_HOME` before starting Spark and uses the active virtual-environment Python for workers.

```bash
```

Use a trusted, version-compatible distribution and verify its provenance and
checksums before execution. PySpark does not install these native Windows
binaries. Keep them outside the Git repository and do not commit native files.

## Java configuration

Set `JAVA_HOME` to the installed JDK before starting Python. Example:

```bash
export JAVA_HOME="/c/Program Files/Eclipse Adoptium/jdk-17.0.21.10002-hotspot"
export PATH="$JAVA_HOME/bin:$PATH"
```

## Local execution

Run this Python example from the activated virtual environment. The
`silver_records` variable represents an iterable of B18 `SilverRecord` values.

```python
from enterprise_ai_data.spark_transformations import (
    ParquetDatasetStore,
    SparkSilverTransformer,
    create_local_spark,
)

spark = create_local_spark(
    app_name="silver-parquet-job",
    warehouse_dir="D:/Career-Projects/_build-temp/pyspark/warehouse",
)

try:
    frame = SparkSilverTransformer(spark).transform(silver_records)

    store = ParquetDatasetStore()
    store.write(frame, "D:/data/enterprise-ai-data/silver")
    restored = store.read(spark, "D:/data/enterprise-ai-data/silver")
    store.validate(restored, "D:/data/enterprise-ai-data/silver")
finally:
    spark.stop()
```

## Validation

Run the B19 tests:

```bash
python -m pytest tests/test_spark_transformations.py -q
```

The tests cover transformation contracts, lineage preservation, schema
validation, partitioned Parquet round trips and repeatable overwrite behavior.

Stop Spark sessions after use. Keep Spark temporary data, warehouses and
generated datasets outside the source repository unless explicitly required.
