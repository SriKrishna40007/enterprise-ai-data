"""Local PySpark transformations and partitioned Parquet persistence.

This module is an optional Spark execution layer. It accepts B18 Silver
records and preserves their source and Bronze lineage.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import (
    DateType,
    IntegerType,
    StringType,
    StructField,
    StructType,
)

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

SILVER_SCHEMA = StructType(
    [
        StructField("record_id", StringType(), nullable=False),
        StructField("source_id", StringType(), nullable=False),
        StructField("original_filename", StringType(), nullable=False),
        StructField("bronze_sha256", StringType(), nullable=False),
        StructField("normalized_sha256", StringType(), nullable=False),
        StructField("normalized_text", StringType(), nullable=False),
        StructField("word_count", IntegerType(), nullable=False),
        StructField("ingested_at_utc", StringType(), nullable=False),
        StructField("parser_version", StringType(), nullable=False),
        StructField("contract_version", StringType(), nullable=False),
        StructField("transformation_version", StringType(), nullable=False),
    ]
)

PARQUET_SCHEMA = StructType(
    [
        *SILVER_SCHEMA.fields,
        StructField("ingestion_date", DateType(), nullable=False),
    ]
)

_REQUIRED_FIELDS = tuple(field.name for field in SILVER_SCHEMA.fields)


class SparkTransformationError(Exception):
    """Base error for Spark transformation failures."""


class SparkRecordContractError(SparkTransformationError):
    """Raised when a Silver input record violates the Spark contract."""


class ParquetDatasetValidationError(SparkTransformationError):
    """Raised when a Parquet dataset fails schema or partition validation."""


def create_local_spark(
    app_name: str = "enterprise-ai-data",
    warehouse_dir: str | Path | None = None,
    master: str = "local[2]",
) -> SparkSession:
    """Create or retrieve a reproducible local Spark session.

    Java 17 or newer must be installed and JAVA_HOME must point to its JDK.
    The warehouse directory is optional and is never placed inside the repo
    unless the caller explicitly supplies a repository path.
    """
    if not master.startswith("local"):
        raise ValueError("This runtime helper only supports local Spark masters.")

    python_executable = sys.executable
    os.environ["PYSPARK_PYTHON"] = python_executable
    os.environ["PYSPARK_DRIVER_PYTHON"] = python_executable

    # Configure Windows Hadoop native libraries before starting the JVM.
    if os.name == "nt":
        hadoop_home = os.environ.get("HADOOP_HOME")
        if hadoop_home:
            native_bin = (Path(hadoop_home) / "bin").resolve()
            if not native_bin.is_dir():
                raise FileNotFoundError(f"HADOOP_HOME bin directory does not exist: {native_bin}")

            native_path = native_bin.as_posix()
            current_path = os.environ.get("PATH", "")
            if native_path.lower() not in current_path.lower():
                os.environ["PATH"] = native_path + os.pathsep + current_path

            java_options = os.environ.get("JAVA_TOOL_OPTIONS", "").strip()
            if "-Djava.library.path=" not in java_options:
                java_options = (f"{java_options} -Djava.library.path={native_path}").strip()
                os.environ["JAVA_TOOL_OPTIONS"] = java_options

    builder = (
        SparkSession.builder.master(master)
        .appName(app_name)
        .config("spark.ui.enabled", "false")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.pyspark.python", python_executable)
        .config("spark.pyspark.driver.python", python_executable)
    )

    if warehouse_dir is not None:
        warehouse = Path(warehouse_dir).resolve()
        warehouse.mkdir(parents=True, exist_ok=True)
        builder = builder.config("spark.sql.warehouse.dir", warehouse.as_uri())

    session = builder.getOrCreate()
    session.sparkContext.setLogLevel("WARN")
    return session


def _record_mapping(record: Any) -> Mapping[str, Any]:
    if isinstance(record, Mapping):
        return record
    if is_dataclass(record) and not isinstance(record, type):
        return asdict(record)
    raise SparkRecordContractError("Each input must be a mapping or dataclass record.")


def _validate_record(record: Any) -> dict[str, Any]:
    values = _record_mapping(record)
    missing = set(_REQUIRED_FIELDS) - values.keys()
    if missing:
        raise SparkRecordContractError(
            f"Silver record is missing required fields: {', '.join(sorted(missing))}."
        )

    result = {field: values[field] for field in _REQUIRED_FIELDS}

    for field in _REQUIRED_FIELDS:
        if field == "word_count":
            continue
        value = result[field]
        if not isinstance(value, str) or not value.strip():
            raise SparkRecordContractError(f"{field} must be a non-empty string.")

    for field in ("bronze_sha256", "normalized_sha256"):
        if not _SHA256_PATTERN.fullmatch(result[field]):
            raise SparkRecordContractError(
                f"{field} must be a lowercase 64-character SHA-256 digest."
            )

    word_count = values["word_count"]
    if isinstance(word_count, bool) or not isinstance(word_count, int) or word_count < 0:
        raise SparkRecordContractError("word_count must be a non-negative integer.")

    try:
        timestamp = datetime.fromisoformat(result["ingested_at_utc"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise SparkRecordContractError(
            "ingested_at_utc must be a valid ISO-8601 timestamp."
        ) from exc

    if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0):
        raise SparkRecordContractError("ingested_at_utc must include a UTC timezone offset.")

    result["word_count"] = word_count
    return result


class SparkSilverTransformer:
    """Transform B18 Silver records using a typed Spark DataFrame."""

    def __init__(self, spark: SparkSession) -> None:
        self.spark = spark

    def transform(self, records: Iterable[Any]) -> DataFrame:
        """Normalize, hash, count and deterministically order Silver records."""
        rows = [_validate_record(record) for record in records]
        record_ids = [row["record_id"] for row in rows]
        if len(record_ids) != len(set(record_ids)):
            raise SparkRecordContractError("Input contains duplicate record_id values.")

        frame = self.spark.createDataFrame(rows, schema=SILVER_SCHEMA)

        canonical_text = F.trim(
            F.regexp_replace(
                F.regexp_replace(F.col("normalized_text"), "\ufeff", ""),
                r"\s+",
                " ",
            )
        )

        frame = (
            frame.withColumn("normalized_text", canonical_text)
            .filter(F.length(F.col("normalized_text")) > 0)
            .withColumn("normalized_sha256", F.sha2(F.col("normalized_text"), 256))
            .withColumn(
                "word_count",
                F.when(
                    F.length(F.col("normalized_text")) == 0,
                    F.lit(0),
                ).otherwise(F.size(F.split(F.col("normalized_text"), r"\s+"))),
            )
            .withColumn(
                "ingestion_date",
                F.to_date(F.to_timestamp(F.col("ingested_at_utc"))),
            )
            .orderBy("source_id", "record_id")
        )

        if frame.filter(F.col("ingestion_date").isNull()).limit(1).count():
            raise SparkRecordContractError(
                "ingested_at_utc could not be converted to an ingestion date."
            )

        return frame


class ParquetDatasetStore:
    """Write, read and validate locally stored partitioned Parquet datasets."""

    _SUPPORTED_MODES = frozenset({"overwrite", "errorifexists", "append", "ignore"})

    def write(
        self,
        frame: DataFrame,
        dataset_path: str | Path,
        partition_by: tuple[str, ...] = ("ingestion_date",),
        mode: str = "overwrite",
    ) -> None:
        """Persist a DataFrame as partitioned Parquet at the supplied path."""
        if mode not in self._SUPPORTED_MODES:
            raise ValueError(f"Unsupported Parquet write mode: {mode!r}.")
        if not partition_by:
            raise ValueError("At least one partition column is required.")

        available = set(frame.columns)
        missing = set(partition_by) - available
        if missing:
            raise ParquetDatasetValidationError(
                f"Missing partition columns: {', '.join(sorted(missing))}."
            )

        null_partition = frame.filter(
            F.expr(" OR ".join(f"`{column}` IS NULL" for column in partition_by))
        )
        if null_partition.limit(1).count():
            raise ParquetDatasetValidationError("Partition columns cannot contain null values.")

        frame.write.mode(mode).partitionBy(*partition_by).parquet(str(dataset_path))

    def read(self, spark: SparkSession, dataset_path: str | Path) -> DataFrame:
        """Read a Parquet dataset using Spark's schema and partition discovery."""
        path = Path(dataset_path)
        if not path.exists() or not path.is_dir():
            raise FileNotFoundError(f"Parquet dataset directory does not exist: {path}")
        return spark.read.parquet(str(path))

    def validate(
        self,
        frame: DataFrame,
        dataset_path: str | Path,
        partition_by: tuple[str, ...] = ("ingestion_date",),
    ) -> None:
        """Validate persisted schema, required values and partition directories."""
        expected = {field.name: field.dataType for field in PARQUET_SCHEMA.fields}
        actual = {field.name: field.dataType for field in frame.schema.fields}

        if actual != expected:
            raise ParquetDatasetValidationError(
                f"Parquet schema mismatch. Expected {expected}; received {actual}."
            )

        missing_partitions = set(partition_by) - actual.keys()
        if missing_partitions:
            raise ParquetDatasetValidationError(
                f"Missing partition columns: {', '.join(sorted(missing_partitions))}."
            )

        required_columns = list(_REQUIRED_FIELDS) + list(partition_by)
        null_condition = " OR ".join(f"`{column}` IS NULL" for column in required_columns)
        if frame.filter(F.expr(null_condition)).limit(1).count():
            raise ParquetDatasetValidationError(
                "Dataset contains null required or partition values."
            )

        root = Path(dataset_path)
        for column in partition_by:
            if not any(root.rglob(f"{column}=*")):
                raise ParquetDatasetValidationError(
                    f"No physical Parquet partition directories found for {column!r}."
                )
