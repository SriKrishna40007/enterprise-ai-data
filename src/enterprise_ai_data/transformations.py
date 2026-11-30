"""Typed, local-first Python and DuckDB transformation pipeline.

Execution order:
1. Validate Bronze records against the typed input contract.
2. Normalize text in Python.
3. Canonicalize, hash and deduplicate records in DuckDB SQL.
4. Materialize typed Silver records and reconcile all record counts.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_ai_data.monitoring import MonitoringService

import duckdb

TRANSFORMATION_VERSION = "1.0"
SUPPORTED_PARSER_VERSIONS = frozenset({"1.0"})
SUPPORTED_CONTRACT_VERSIONS = frozenset({"1.0"})
ELIGIBLE_BRONZE_STATUSES = frozenset({"accepted", "changed", "duplicate"})
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class TransformationError(Exception):
    """Base error for transformation failures."""


class TransformationContractError(TransformationError):
    """Raised when a record violates a transformation contract."""


class TransformationCountError(TransformationError):
    """Raised when transformation record counts do not reconcile."""


@dataclass(frozen=True)
class BronzeRecord:
    """Validated representation of an eligible immutable Bronze record."""

    record_id: str
    source_id: str
    original_filename: str
    content_sha256: str
    ingested_at_utc: str
    parser_version: str
    contract_version: str
    status: str
    extracted_text: str

    def __post_init__(self) -> None:
        for field_name in (
            "record_id",
            "source_id",
            "original_filename",
            "ingested_at_utc",
            "parser_version",
            "contract_version",
            "status",
            "extracted_text",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise TransformationContractError(f"{field_name} must be a non-empty string.")

        if not isinstance(self.content_sha256, str) or not _SHA256_PATTERN.fullmatch(
            self.content_sha256
        ):
            raise TransformationContractError(
                "content_sha256 must be a lowercase 64-character SHA-256 digest."
            )

        try:
            timestamp = datetime.fromisoformat(self.ingested_at_utc.replace("Z", "+00:00"))
        except ValueError as exc:
            raise TransformationContractError(
                "ingested_at_utc must be a valid ISO-8601 timestamp."
            ) from exc

        if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0):
            raise TransformationContractError("ingested_at_utc must include a UTC timezone offset.")

        if self.parser_version not in SUPPORTED_PARSER_VERSIONS:
            raise TransformationContractError(
                f"Unsupported parser_version: {self.parser_version!r}."
            )

        if self.contract_version not in SUPPORTED_CONTRACT_VERSIONS:
            raise TransformationContractError(
                f"Unsupported contract_version: {self.contract_version!r}."
            )

        if self.status not in ELIGIBLE_BRONZE_STATUSES:
            raise TransformationContractError(
                f"Bronze status {self.status!r} is not eligible for transformation."
            )

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> BronzeRecord:
        """Build a strict typed contract from an ingestion record mapping."""
        required = {
            "record_id",
            "source_id",
            "original_filename",
            "content_sha256",
            "ingested_at_utc",
            "parser_version",
            "contract_version",
            "status",
            "extracted_text",
        }
        missing = required - value.keys()
        if missing:
            raise TransformationContractError(
                f"Bronze record is missing required fields: {', '.join(sorted(missing))}."
            )
        return cls(**{key: value[key] for key in required})


@dataclass(frozen=True)
class SilverRecord:
    """Canonicalized output record produced by the transformation pipeline."""

    record_id: str
    source_id: str
    original_filename: str
    bronze_sha256: str
    normalized_sha256: str
    normalized_text: str
    word_count: int
    ingested_at_utc: str
    parser_version: str
    contract_version: str
    transformation_version: str = TRANSFORMATION_VERSION

    def to_dict(self) -> dict[str, object]:
        """Return a serializable representation of the Silver record."""
        return asdict(self)


@dataclass(frozen=True)
class TransformationResult:
    """Immutable output and reconciliation metrics for one pipeline run."""

    input_count: int
    valid_count: int
    output_count: int
    rejected_count: int
    duplicate_count: int
    records: tuple[SilverRecord, ...]

    def __post_init__(self) -> None:
        values = (
            self.input_count,
            self.valid_count,
            self.output_count,
            self.rejected_count,
            self.duplicate_count,
        )
        if any(not isinstance(value, int) or value < 0 for value in values):
            raise TransformationCountError("Transformation counts must be non-negative integers.")
        if self.valid_count + self.rejected_count != self.input_count:
            raise TransformationCountError(
                "Input count does not reconcile with valid and rejected."
            )
        if self.output_count + self.duplicate_count != self.valid_count:
            raise TransformationCountError(
                "Valid count does not reconcile with output and duplicates."
            )
        if self.output_count != len(self.records):
            raise TransformationCountError("Output count does not match the Silver record count.")


def normalize_text(value: str) -> str:
    """Apply deterministic Unicode and line-ending normalization in Python."""
    if not isinstance(value, str):
        raise TransformationContractError("Extracted text must be a string.")
    normalized = unicodedata.normalize("NFC", value.replace("\ufeff", ""))
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.strip()
    if not normalized:
        raise TransformationContractError("Extracted text is empty after normalization.")
    return normalized


class DuckDBSqlTransformer:
    """Perform SQL canonicalization, hashing and source-scoped deduplication."""

    def transform(self, records: Iterable[BronzeRecord]) -> tuple[SilverRecord, ...]:
        rows = tuple(records)
        if not rows:
            return ()

        connection = duckdb.connect(database=":memory:")
        try:
            connection.execute(
                """
                CREATE TABLE bronze_stage (
                    record_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    original_filename VARCHAR NOT NULL,
                    content_sha256 VARCHAR NOT NULL,
                    ingested_at_utc VARCHAR NOT NULL,
                    parser_version VARCHAR NOT NULL,
                    contract_version VARCHAR NOT NULL,
                    extracted_text VARCHAR NOT NULL
                )
                """
            )
            connection.executemany(
                """
                INSERT INTO bronze_stage VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        record.record_id,
                        record.source_id,
                        record.original_filename,
                        record.content_sha256,
                        record.ingested_at_utc,
                        record.parser_version,
                        record.contract_version,
                        record.extracted_text,
                    )
                    for record in rows
                ],
            )
            result = connection.execute(
                """
                WITH canonicalized AS (
                    SELECT
                        record_id,
                        source_id,
                        original_filename,
                        content_sha256 AS bronze_sha256,
                        ingested_at_utc,
                        parser_version,
                        contract_version,
                        regexp_replace(
                            trim(extracted_text),
                            '[[:space:]]+',
                            ' ',
                            'g'
                        ) AS normalized_text
                    FROM bronze_stage
                ),
                hashed AS (
                    SELECT
                        *,
                        sha256(normalized_text) AS normalized_sha256
                    FROM canonicalized
                    WHERE normalized_text <> ''
                ),
                ranked AS (
                    SELECT
                        *,
                        row_number() OVER (
                            PARTITION BY source_id, normalized_sha256
                            ORDER BY ingested_at_utc, record_id
                        ) AS duplicate_rank
                    FROM hashed
                )
                SELECT
                    record_id,
                    source_id,
                    original_filename,
                    bronze_sha256,
                    normalized_sha256,
                    normalized_text,
                    ingested_at_utc,
                    parser_version,
                    contract_version
                FROM ranked
                WHERE duplicate_rank = 1
                ORDER BY source_id, record_id
                """
            ).fetchall()

            return tuple(
                SilverRecord(
                    record_id=row[0],
                    source_id=row[1],
                    original_filename=row[2],
                    bronze_sha256=row[3],
                    normalized_sha256=row[4],
                    normalized_text=row[5],
                    word_count=len(row[5].split()),
                    ingested_at_utc=row[6],
                    parser_version=row[7],
                    contract_version=row[8],
                )
                for row in result
            )
        finally:
            connection.close()


class TransformationPipeline:
    """Run typed Python validation and normalization followed by DuckDB SQL."""

    def __init__(
        self,
        sql_transformer: DuckDBSqlTransformer | None = None,
        monitoring: MonitoringService | None = None,
    ) -> None:
        self.sql_transformer = sql_transformer or DuckDBSqlTransformer()
        self.monitoring = monitoring

    def transform(
        self,
        records: Iterable[BronzeRecord | Mapping[str, Any]],
    ) -> TransformationResult:
        if self.monitoring is None:
            return self._transform_impl(records)

        started = time.perf_counter()
        try:
            result = self._transform_impl(records)
        except Exception as exc:
            try:
                self.monitoring.record_event(
                    component="transformation",
                    operation="bronze_to_silver",
                    status="failure",
                    duration_ms=(time.perf_counter() - started) * 1000,
                    metadata={"error_type": type(exc).__name__},
                )
            except Exception:
                pass
            raise

        try:
            self.monitoring.record_event(
                component="transformation",
                operation="bronze_to_silver",
                status="success",
                duration_ms=(time.perf_counter() - started) * 1000,
                metadata={
                    "records_in": result.input_count,
                    "records_out": result.output_count,
                    "rejected": result.rejected_count,
                    "duplicate_count": result.duplicate_count,
                },
            )
        except Exception:
            pass
        return result

    def _transform_impl(
        self,
        records: Iterable[BronzeRecord | Mapping[str, Any]],
    ) -> TransformationResult:
        """Transform an iterable and account for every input record.

        Invalid records are rejected individually. Duplicate record IDs are
        rejected after the first occurrence. Content duplicates are counted
        separately by the SQL stage, scoped to each source ID.
        """
        inputs = tuple(records)
        valid: list[BronzeRecord] = []
        seen_record_ids: set[str] = set()
        rejected_count = 0

        for item in inputs:
            try:
                record = item if isinstance(item, BronzeRecord) else BronzeRecord.from_mapping(item)
                if record.record_id in seen_record_ids:
                    raise TransformationContractError("Duplicate record_id in input batch.")
                normalized = normalize_text(record.extracted_text)
                seen_record_ids.add(record.record_id)
                valid.append(
                    BronzeRecord(
                        record_id=record.record_id,
                        source_id=record.source_id,
                        original_filename=record.original_filename,
                        content_sha256=record.content_sha256,
                        ingested_at_utc=record.ingested_at_utc,
                        parser_version=record.parser_version,
                        contract_version=record.contract_version,
                        status=record.status,
                        extracted_text=normalized,
                    )
                )
            except (TransformationContractError, TypeError, AttributeError):
                rejected_count += 1

        silver_records = self.sql_transformer.transform(valid)
        valid_count = len(valid)
        output_count = len(silver_records)
        duplicate_count = valid_count - output_count

        return TransformationResult(
            input_count=len(inputs),
            valid_count=valid_count,
            output_count=output_count,
            rejected_count=rejected_count,
            duplicate_count=duplicate_count,
            records=silver_records,
        )
