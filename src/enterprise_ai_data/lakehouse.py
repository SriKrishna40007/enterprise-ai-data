"""Local-first Bronze, Silver and Gold lakehouse promotion pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import (
    DateType,
    DoubleType,
    LongType,
    StringType,
)

from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.spark_transformations import (
    ParquetDatasetStore,
    SparkSilverTransformer,
)
from enterprise_ai_data.transformations import (
    TRANSFORMATION_VERSION,
    BronzeRecord,
    TransformationPipeline,
)

LAKEHOUSE_CONTRACT_VERSION = "1.2"
ELIGIBLE_BRONZE_STATUSES = frozenset({"accepted", "changed", "duplicate"})

GOLD_SCHEMA = {
    "ingestion_date": DateType(),
    "source_id": StringType(),
    "record_count": LongType(),
    "total_word_count": LongType(),
    "average_word_count": DoubleType(),
    "distinct_content_count": LongType(),
}


class LakehousePromotionError(Exception):
    """Raised when a lakehouse layer cannot be safely promoted."""


@dataclass(frozen=True)
class LakehouseRunResult:
    """Summary of one validated and published lakehouse run."""

    run_id: str
    status: str
    input_count: int
    eligible_bronze_count: int
    excluded_bronze_count: int
    rejected_count: int
    silver_count: int
    gold_count: int
    duplicate_count: int
    silver_path: str
    gold_path: str
    manifest_path: str


class LakehousePipeline:
    """Build immutable, versioned Silver and Gold datasets from Bronze."""

    def __init__(
        self,
        ingestion: DocumentIngestionService,
        lakehouse_dir: str | Path,
    ) -> None:
        self.ingestion = ingestion
        self.root = Path(lakehouse_dir).resolve()
        self.runs_dir = self.root / "runs"
        self.staging_dir = self.root / ".staging"
        self.current_path = self.root / "current.json"
        self.parquet = ParquetDatasetStore()
        self.transformations = TransformationPipeline()

        self.root.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    def _load_bronze_records(
        self,
    ) -> tuple[list[BronzeRecord], list[dict[str, object]], int]:
        """Load eligible Bronze records and retain the complete metadata population."""
        metadata_rows = self.ingestion.list_records()
        bronze_root = self.ingestion.bronze_dir.resolve()
        records: list[BronzeRecord] = []
        excluded_count = 0

        for metadata in metadata_rows:
            if metadata["status"] not in ELIGIBLE_BRONZE_STATUSES:
                excluded_count += 1
                continue

            raw_path = metadata.get("bronze_path")
            if not isinstance(raw_path, str) or not raw_path:
                raise LakehousePromotionError(
                    f"Eligible Bronze record has no storage path: {metadata['record_id']}"
                )

            path = Path(raw_path).resolve()
            if not path.is_relative_to(bronze_root):
                raise LakehousePromotionError(
                    f"Bronze path escapes the configured storage root: {metadata['record_id']}"
                )

            try:
                content = path.read_bytes()
            except OSError as exc:
                raise LakehousePromotionError(
                    f"Cannot read Bronze record {metadata['record_id']}."
                ) from exc

            digest = hashlib.sha256(content).hexdigest()
            if digest != metadata["content_sha256"]:
                raise LakehousePromotionError(
                    f"Bronze checksum mismatch for record {metadata['record_id']}."
                )

            if len(content) != metadata["file_size_bytes"]:
                raise LakehousePromotionError(
                    f"Bronze file size mismatch for record {metadata['record_id']}."
                )

            try:
                extracted_text = content.decode("utf-8-sig", errors="strict")
            except UnicodeDecodeError as exc:
                raise LakehousePromotionError(
                    f"Bronze record {metadata['record_id']} is not valid UTF-8."
                ) from exc

            if "\x00" in extracted_text or not extracted_text.strip():
                raise LakehousePromotionError(
                    f"Bronze record {metadata['record_id']} has unusable text."
                )

            try:
                records.append(
                    BronzeRecord(
                        record_id=metadata["record_id"],
                        source_id=metadata["source_id"],
                        original_filename=metadata["original_filename"],
                        content_sha256=digest,
                        ingested_at_utc=metadata["ingested_at_utc"],
                        parser_version=metadata["parser_version"],
                        contract_version=metadata["contract_version"],
                        status=metadata["status"],
                        extracted_text=extracted_text,
                    )
                )
            except (TypeError, ValueError) as exc:
                raise LakehousePromotionError(
                    f"Bronze contract validation failed for {metadata['record_id']}."
                ) from exc

        if not records:
            raise LakehousePromotionError("No eligible Bronze records are available for promotion.")

        records.sort(key=lambda item: (item.source_id, item.record_id))
        return records, metadata_rows, excluded_count

    @staticmethod
    def _build_run_id(metadata_rows: list[dict[str, object]]) -> str:
        """Derive a stable ID from the complete persisted ingestion population."""
        identity_fields = (
            "record_id",
            "source_id",
            "content_sha256",
            "file_size_bytes",
            "ingested_at_utc",
            "parser_version",
            "contract_version",
            "status",
        )
        population = [{field: row.get(field) for field in identity_fields} for row in metadata_rows]
        population.sort(
            key=lambda row: (
                str(row["source_id"]),
                str(row["record_id"]),
            )
        )
        payload = {
            "lakehouse_contract": LAKEHOUSE_CONTRACT_VERSION,
            "transformation_version": TRANSFORMATION_VERSION,
            "ingestion_population": population,
        }
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:24]

    @staticmethod
    def _build_lineage(
        bronze_records: list[BronzeRecord],
        silver_records: tuple[Any, ...],
        duplicate_count: int,
    ) -> dict[str, Any]:
        """Build deterministic Bronze-to-Silver and Silver-to-Gold lineage."""
        silver_by_id = {item.record_id: item for item in silver_records}
        if len(silver_by_id) != len(silver_records):
            raise LakehousePromotionError("Silver lineage contains duplicate record IDs.")

        bronze_ids = [item.record_id for item in bronze_records]
        if len(set(bronze_ids)) != len(bronze_ids):
            raise LakehousePromotionError("Bronze lineage contains duplicate record IDs.")

        bronze_to_silver = []
        promoted_ids = set()

        for bronze in sorted(bronze_records, key=lambda item: (item.source_id, item.record_id)):
            silver = silver_by_id.get(bronze.record_id)
            entry = {
                "source_id": bronze.source_id,
                "bronze_record_id": bronze.record_id,
                "bronze_sha256": bronze.content_sha256,
                "parser_version": bronze.parser_version,
                "contract_version": bronze.contract_version,
                "ingested_at_utc": bronze.ingested_at_utc,
            }

            if silver is None:
                entry.update(
                    {
                        "outcome": "deduplicated",
                        "silver_record_id": None,
                        "deduplication_reason": "source_scoped_normalized_content_duplicate",
                    }
                )
            else:
                if (
                    silver.source_id != bronze.source_id
                    or silver.bronze_sha256 != bronze.content_sha256
                    or silver.parser_version != bronze.parser_version
                    or silver.contract_version != bronze.contract_version
                ):
                    raise LakehousePromotionError(
                        f"Bronze-to-Silver provenance mismatch for {bronze.record_id}."
                    )
                entry.update(
                    {
                        "outcome": "promoted",
                        "silver_record_id": silver.record_id,
                        "normalized_sha256": silver.normalized_sha256,
                        "transformation_version": silver.transformation_version,
                    }
                )
                promoted_ids.add(silver.record_id)

            bronze_to_silver.append(entry)

        if promoted_ids != set(silver_by_id):
            raise LakehousePromotionError("Silver records do not reconcile to Bronze lineage.")

        deduplicated_count = sum(item["outcome"] == "deduplicated" for item in bronze_to_silver)
        if deduplicated_count != duplicate_count:
            raise LakehousePromotionError("Deduplicated Bronze lineage count does not reconcile.")

        gold_groups: dict[tuple[str, str], list[str]] = {}
        for silver in silver_records:
            if not isinstance(silver.ingested_at_utc, str) or len(silver.ingested_at_utc) < 10:
                raise LakehousePromotionError(
                    f"Invalid Silver ingestion timestamp for {silver.record_id}."
                )
            group = (silver.ingested_at_utc[:10], silver.source_id)
            gold_groups.setdefault(group, []).append(silver.record_id)

        silver_to_gold = [
            {
                "ingestion_date": date,
                "source_id": source,
                "silver_record_ids": sorted(record_ids),
            }
            for (date, source), record_ids in sorted(gold_groups.items())
        ]
        return {
            "bronze_to_silver": bronze_to_silver,
            "silver_to_gold": silver_to_gold,
        }

    @staticmethod
    def _validate_manifest_lineage(manifest: dict[str, Any]) -> None:
        """Validate lineage references and reconcile all layer populations."""
        lineage = manifest.get("lineage")
        bronze_rows = manifest.get("bronze_records")
        if not isinstance(lineage, dict) or not isinstance(bronze_rows, list):
            raise LakehousePromotionError("Manifest lineage or Bronze metadata is malformed.")

        bronze_links = lineage.get("bronze_to_silver")
        gold_links = lineage.get("silver_to_gold")
        if not isinstance(bronze_links, list) or not isinstance(gold_links, list):
            raise LakehousePromotionError("Manifest lineage collections are malformed.")

        bronze_by_id = {}
        for row in bronze_rows:
            if not isinstance(row, dict):
                raise LakehousePromotionError("Manifest Bronze metadata row is malformed.")
            record_id = row.get("record_id")
            if not isinstance(record_id, str) or not record_id or record_id in bronze_by_id:
                raise LakehousePromotionError(
                    "Manifest Bronze record IDs are invalid or duplicated."
                )
            bronze_by_id[record_id] = row

        if len(bronze_links) != len(bronze_by_id):
            raise LakehousePromotionError("Bronze lineage does not cover every eligible record.")

        seen_bronze = set()
        seen_silver = set()
        deduplicated = 0

        for link in bronze_links:
            if not isinstance(link, dict):
                raise LakehousePromotionError("Bronze-to-Silver lineage entry is malformed.")
            bronze_id = link.get("bronze_record_id")
            if bronze_id not in bronze_by_id or bronze_id in seen_bronze:
                raise LakehousePromotionError(
                    "Bronze lineage contains an unknown or repeated record."
                )
            seen_bronze.add(bronze_id)
            bronze = bronze_by_id[bronze_id]

            for field in ("source_id", "parser_version", "contract_version"):
                if link.get(field) != bronze.get(field):
                    raise LakehousePromotionError(
                        f"Bronze lineage {field} mismatch for {bronze_id}."
                    )
            if link.get("bronze_sha256") != bronze.get("content_sha256"):
                raise LakehousePromotionError(f"Bronze checksum lineage mismatch for {bronze_id}.")
            if link.get("ingested_at_utc") != bronze.get("ingested_at_utc"):
                raise LakehousePromotionError(f"Bronze timestamp lineage mismatch for {bronze_id}.")

            outcome = link.get("outcome")
            silver_id = link.get("silver_record_id")
            if outcome == "promoted":
                if silver_id != bronze_id or silver_id in seen_silver:
                    raise LakehousePromotionError(
                        "Promoted Silver lineage is invalid or duplicated."
                    )
                if not all(
                    isinstance(link.get(field), str) and link[field]
                    for field in ("normalized_sha256", "transformation_version")
                ):
                    raise LakehousePromotionError("Promoted Silver provenance is incomplete.")
                seen_silver.add(silver_id)
            elif outcome == "deduplicated":
                if silver_id is not None or link.get("deduplication_reason") != (
                    "source_scoped_normalized_content_duplicate"
                ):
                    raise LakehousePromotionError("Deduplicated Bronze lineage is invalid.")
                deduplicated += 1
            else:
                raise LakehousePromotionError("Bronze lineage contains an unknown outcome.")

        if len(seen_silver) != manifest.get("silver_count"):
            raise LakehousePromotionError("Bronze-to-Silver lineage count does not reconcile.")
        if deduplicated != manifest.get("duplicate_count"):
            raise LakehousePromotionError("Duplicate lineage count does not reconcile.")

        grouped_silver = set()
        for group in gold_links:
            if not isinstance(group, dict):
                raise LakehousePromotionError("Silver-to-Gold lineage group is malformed.")
            date = group.get("ingestion_date")
            source = group.get("source_id")
            record_ids = group.get("silver_record_ids")
            if (
                not isinstance(date, str)
                or len(date) != 10
                or not isinstance(source, str)
                or not isinstance(record_ids, list)
                or not record_ids
            ):
                raise LakehousePromotionError("Silver-to-Gold lineage group has invalid fields.")

            for record_id in record_ids:
                if record_id not in seen_silver or record_id in grouped_silver:
                    raise LakehousePromotionError(
                        "Gold lineage references an unknown or repeated Silver record."
                    )
                bronze = bronze_by_id[record_id]
                if bronze.get("source_id") != source:
                    raise LakehousePromotionError(
                        "Gold lineage source does not match Bronze provenance."
                    )
                if bronze.get("ingested_at_utc", "")[:10] != date:
                    raise LakehousePromotionError(
                        "Gold lineage date does not match Bronze provenance."
                    )
                grouped_silver.add(record_id)

        if grouped_silver != seen_silver:
            raise LakehousePromotionError(
                "Silver-to-Gold lineage does not cover every Silver record."
            )
        if len(gold_links) != manifest.get("gold_count"):
            raise LakehousePromotionError("Silver-to-Gold lineage group count does not reconcile.")

    @staticmethod
    def _validate_manifest_counts(manifest: dict[str, Any]) -> None:
        """Enforce complete Bronze-to-Silver count reconciliation."""
        fields = (
            "input_count",
            "eligible_bronze_count",
            "excluded_bronze_count",
            "valid_bronze_count",
            "transformation_rejected_count",
            "rejected_count",
            "silver_count",
            "duplicate_count",
            "gold_count",
        )
        counts = {}
        for field in fields:
            value = manifest.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise LakehousePromotionError(
                    f"Manifest count {field!r} must be a non-negative integer."
                )
            counts[field] = value

        if counts["input_count"] != (
            counts["eligible_bronze_count"] + counts["excluded_bronze_count"]
        ):
            raise LakehousePromotionError(
                "Manifest input count does not reconcile with eligible and excluded Bronze."
            )

        if counts["eligible_bronze_count"] != (
            counts["valid_bronze_count"] + counts["transformation_rejected_count"]
        ):
            raise LakehousePromotionError("Manifest eligible Bronze count does not reconcile.")

        if counts["valid_bronze_count"] != (counts["silver_count"] + counts["duplicate_count"]):
            raise LakehousePromotionError(
                "Manifest valid count does not reconcile with Silver and duplicates."
            )

        if counts["rejected_count"] != (
            counts["excluded_bronze_count"] + counts["transformation_rejected_count"]
        ):
            raise LakehousePromotionError("Manifest rejected count does not reconcile.")

    @staticmethod
    def _write_json(path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as output:
                json.dump(value, output, indent=2, sort_keys=True)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _gold_frame(silver: DataFrame) -> DataFrame:
        """Build deterministic source/date-level analytics from Silver."""
        return (
            silver.groupBy("ingestion_date", "source_id")
            .agg(
                F.countDistinct("record_id").alias("record_count"),
                F.sum("word_count").alias("total_word_count"),
                F.avg("word_count").alias("average_word_count"),
                F.countDistinct("normalized_sha256").alias("distinct_content_count"),
            )
            .select(
                "ingestion_date",
                "source_id",
                "record_count",
                "total_word_count",
                "average_word_count",
                "distinct_content_count",
            )
            .orderBy("ingestion_date", "source_id")
        )

    @staticmethod
    def _validate_gold(frame: DataFrame, dataset_path: Path) -> None:
        actual = {field.name: field.dataType for field in frame.schema.fields}
        if actual != GOLD_SCHEMA:
            raise LakehousePromotionError(
                f"Gold schema mismatch. Expected {GOLD_SCHEMA}; received {actual}."
            )

        if frame.limit(1).count() == 0:
            raise LakehousePromotionError("Gold dataset must not be empty.")

        null_condition = " OR ".join(f"`{column}` IS NULL" for column in GOLD_SCHEMA)
        if frame.filter(F.expr(null_condition)).limit(1).count():
            raise LakehousePromotionError("Gold dataset contains null required values.")

        invalid_counts = frame.filter(
            (F.col("record_count") <= 0)
            | (F.col("total_word_count") < 0)
            | (F.col("average_word_count") < 0)
            | (F.col("distinct_content_count") <= 0)
            | (F.col("distinct_content_count") > F.col("record_count"))
        )
        if invalid_counts.limit(1).count():
            raise LakehousePromotionError("Gold dataset contains invalid aggregate values.")

        if not any(dataset_path.rglob("ingestion_date=*")):
            raise LakehousePromotionError("Gold dataset has no physical ingestion_date partitions.")

    def _validate_existing_run(
        self,
        spark: SparkSession,
        run_dir: Path,
        run_id: str,
    ) -> dict[str, Any]:
        """Validate a previously completed run before reusing it."""
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise LakehousePromotionError(f"Existing run {run_id} has no manifest.")

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LakehousePromotionError(
                f"Existing run {run_id} has an unreadable manifest."
            ) from exc

        if (
            manifest.get("run_id") != run_id
            or manifest.get("status") != "validated"
            or manifest.get("lakehouse_contract_version") != LAKEHOUSE_CONTRACT_VERSION
        ):
            raise LakehousePromotionError(f"Existing run {run_id} has incompatible metadata.")
        self._validate_manifest_counts(manifest)
        self._validate_manifest_lineage(manifest)

        silver_path = run_dir / "silver"
        gold_path = run_dir / "gold"

        try:
            silver = self.parquet.read(spark, silver_path)
            self.parquet.validate(silver, silver_path)
            gold = spark.read.parquet(str(gold_path))
            self._validate_gold(gold, gold_path)
        except Exception as exc:
            raise LakehousePromotionError(
                f"Existing run {run_id} failed dataset validation."
            ) from exc

        if silver.count() != manifest["silver_count"]:
            raise LakehousePromotionError(f"Existing run {run_id} has a Silver count mismatch.")
        if gold.count() != manifest["gold_count"]:
            raise LakehousePromotionError(f"Existing run {run_id} has a Gold count mismatch.")

        return manifest

    def _publish_pointer(self, run_id: str) -> None:
        """Atomically switch current.json only after the run is complete."""
        run_dir = self.runs_dir / run_id
        pointer = {
            "run_id": run_id,
            "run_path": str(run_dir.relative_to(self.root)).replace("\\", "/"),
            "lakehouse_contract_version": LAKEHOUSE_CONTRACT_VERSION,
        }
        self._write_json(self.current_path, pointer)

    def run(self, spark: SparkSession) -> LakehouseRunResult:
        """Validate, build, persist and publish one reproducible lakehouse run."""
        bronze_records, metadata_rows, excluded_count = self._load_bronze_records()
        input_count = len(metadata_rows)
        eligible_count = len(bronze_records)
        run_id = self._build_run_id(metadata_rows)
        final_dir = self.runs_dir / run_id

        if final_dir.exists():
            manifest = self._validate_existing_run(spark, final_dir, run_id)
            self._publish_pointer(run_id)
            return self._result(final_dir, manifest)

        transformation = self.transformations.transform(bronze_records)
        if transformation.rejected_count:
            raise LakehousePromotionError(
                f"Silver promotion rejected {transformation.rejected_count} Bronze records."
            )
        if not transformation.records:
            raise LakehousePromotionError("Silver promotion produced no records.")

        staging = self.staging_dir / uuid.uuid4().hex
        staging.mkdir(parents=True, exist_ok=False)

        try:
            silver = SparkSilverTransformer(spark).transform(transformation.records)
            silver_path = staging / "silver"
            gold_path = staging / "gold"

            self.parquet.write(silver, silver_path)
            persisted_silver = self.parquet.read(spark, silver_path)
            self.parquet.validate(persisted_silver, silver_path)

            silver_count = persisted_silver.count()
            if silver_count != transformation.output_count:
                raise LakehousePromotionError(
                    "Silver persisted count does not match transformation output."
                )

            gold = self._gold_frame(persisted_silver)
            gold.write.mode("errorifexists").partitionBy("ingestion_date").parquet(str(gold_path))

            persisted_gold = spark.read.parquet(str(gold_path))
            self._validate_gold(persisted_gold, gold_path)
            gold_count = persisted_gold.count()

            rejected_count = excluded_count + transformation.rejected_count
            manifest: dict[str, Any] = {
                "run_id": run_id,
                "status": "validated",
                "lakehouse_contract_version": LAKEHOUSE_CONTRACT_VERSION,
                "transformation_version": TRANSFORMATION_VERSION,
                "input_count": input_count,
                "eligible_bronze_count": eligible_count,
                "excluded_bronze_count": excluded_count,
                "valid_bronze_count": transformation.valid_count,
                "transformation_rejected_count": transformation.rejected_count,
                "rejected_count": rejected_count,
                "silver_count": silver_count,
                "gold_count": gold_count,
                "duplicate_count": transformation.duplicate_count,
                "bronze_records": [
                    {
                        "record_id": record.record_id,
                        "source_id": record.source_id,
                        "original_filename": record.original_filename,
                        "content_sha256": record.content_sha256,
                        "ingested_at_utc": record.ingested_at_utc,
                        "parser_version": record.parser_version,
                        "contract_version": record.contract_version,
                        "status": record.status,
                    }
                    for record in bronze_records
                ],
                "lineage": self._build_lineage(
                    bronze_records,
                    transformation.records,
                    transformation.duplicate_count,
                ),
                "silver_schema": persisted_silver.schema.jsonValue(),
                "gold_schema": persisted_gold.schema.jsonValue(),
            }
            self._validate_manifest_counts(manifest)
            self._validate_manifest_lineage(manifest)
            self._write_json(staging / "manifest.json", manifest)

            # Publish the complete validated run before switching the pointer.
            os.replace(staging, final_dir)
            self._publish_pointer(run_id)

            return self._result(final_dir, manifest)
        except Exception:
            if staging.exists():
                shutil.rmtree(staging)
            raise

    @staticmethod
    def _result(
        run_dir: Path,
        manifest: dict[str, Any],
    ) -> LakehouseRunResult:
        return LakehouseRunResult(
            run_id=manifest["run_id"],
            status="published",
            input_count=manifest["input_count"],
            eligible_bronze_count=manifest["eligible_bronze_count"],
            excluded_bronze_count=manifest["excluded_bronze_count"],
            rejected_count=manifest["rejected_count"],
            silver_count=manifest["silver_count"],
            gold_count=manifest["gold_count"],
            duplicate_count=manifest["duplicate_count"],
            silver_path=str(run_dir / "silver"),
            gold_path=str(run_dir / "gold"),
            manifest_path=str(run_dir / "manifest.json"),
        )

    def current_run(self) -> dict[str, Any]:
        """Read and validate the currently published run pointer and manifest."""
        if not self.current_path.is_file():
            raise FileNotFoundError("No lakehouse run has been published.")

        try:
            pointer = json.loads(self.current_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LakehousePromotionError("The current lakehouse pointer is invalid.") from exc

        if not isinstance(pointer, dict):
            raise LakehousePromotionError("The current lakehouse pointer must be an object.")

        run_id = pointer.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{24}", run_id):
            raise LakehousePromotionError("The current run ID is invalid.")

        expected_relative_path = f"runs/{run_id}"
        if pointer.get("run_path") != expected_relative_path:
            raise LakehousePromotionError("The current pointer contains an unexpected run path.")

        if pointer.get("lakehouse_contract_version") != LAKEHOUSE_CONTRACT_VERSION:
            raise LakehousePromotionError(
                "The current pointer uses an unsupported lakehouse contract."
            )

        expected_path = (self.root / expected_relative_path).resolve()
        if not expected_path.is_relative_to(self.runs_dir.resolve()):
            raise LakehousePromotionError(
                "The current pointer escapes the lakehouse runs directory."
            )
        if not expected_path.is_dir():
            raise LakehousePromotionError("The current pointer references a missing run.")

        manifest_path = expected_path / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LakehousePromotionError(
                "The current run manifest is missing or invalid."
            ) from exc

        if (
            not isinstance(manifest, dict)
            or manifest.get("run_id") != run_id
            or manifest.get("status") != "validated"
            or manifest.get("lakehouse_contract_version") != LAKEHOUSE_CONTRACT_VERSION
        ):
            raise LakehousePromotionError(
                "The current pointer does not match a validated run manifest."
            )

        self._validate_manifest_counts(manifest)
        self._validate_manifest_lineage(manifest)

        if not (expected_path / "silver").is_dir():
            raise LakehousePromotionError("The current run has no Silver dataset.")
        if not (expected_path / "gold").is_dir():
            raise LakehousePromotionError("The current run has no Gold dataset.")

        return pointer
