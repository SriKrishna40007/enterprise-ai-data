"""Tests for B17 resumable batch and incremental ingestion."""

import sqlite3
from types import SimpleNamespace

import pytest

from enterprise_ai_data.authorization import (
    AuthenticationError,
    DocumentAuthorizationService,
    PermissionDenied,
)
from enterprise_ai_data.authorized_ingestion import AuthorizedIngestionService
from enterprise_ai_data.batch_ingestion import (
    BatchDocument,
    BatchIngestionService,
)
from enterprise_ai_data.data_quality import DatasetSchema, FieldRule
from enterprise_ai_data.ingestion import DocumentIngestionService


class FakeIndexingService:
    """Deterministic indexing boundary for batch coordinator tests."""

    def __init__(self, ingestion):
        self.ingestion = ingestion
        self.indexed = []
        self.deleted = []
        self.fail_next = False

    def index_record(self, record):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("Simulated indexing interruption.")

        record_id = record["record_id"] if isinstance(record, dict) else record.record_id
        self.indexed.append(record_id)
        return SimpleNamespace(status="indexed")

    def delete_source(self, source_id):
        self.deleted.append(source_id)
        return 1


@pytest.fixture
def services(tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "security" / "authorization.sqlite3")
    owner_token = authorization.create_principal("owner")
    other_token = authorization.create_principal("other")

    ingestion = DocumentIngestionService(tmp_path / "data")
    authorized = AuthorizedIngestionService(authorization, ingestion)
    indexing = FakeIndexingService(ingestion)
    batch = BatchIngestionService(
        authorized,
        indexing,
        tmp_path / "checkpoints" / "batches.sqlite3",
    )

    return {
        "authorization": authorization,
        "owner_token": owner_token,
        "other_token": other_token,
        "ingestion": ingestion,
        "indexing": indexing,
        "batch": batch,
    }


def document(source_id="source-001", content=b"Initial document content."):
    return BatchDocument(
        source_id=source_id,
        filename="notes.txt",
        content=content,
        declared_media_type="text/plain",
    )


def run(services, batch_id, documents, *, token=None, complete=False):
    return services["batch"].run_batch(
        batch_id=batch_id,
        source_group="group-one",
        credential=token or services["owner_token"],
        documents=documents,
        complete_snapshot=complete,
    )


def test_initial_batch_ingests_and_indexes_documents(services):
    result = run(
        services,
        "batch-001",
        [document(), document("source-002", b"Second document.")],
    )

    assert result.status == "completed"
    assert result.processed == 2
    assert result.unchanged == 0
    assert result.pending == 0
    assert len(services["indexing"].indexed) == 2
    assert len(services["ingestion"].list_records()) == 2


def test_unchanged_content_is_not_reingested_or_reindexed(services):
    first = run(services, "batch-001", [document()])
    second = run(services, "batch-002", [document()])

    assert first.processed == 1
    assert second.unchanged == 1
    assert len(services["ingestion"].list_records("source-001")) == 1
    assert len(services["indexing"].indexed) == 1


def test_other_owner_cannot_advance_unchanged_source_checkpoint(services):
    run(services, "batch-owner", [document()])

    with pytest.raises(PermissionDenied):
        run(
            services,
            "batch-other-owner",
            [document()],
            token=services["other_token"],
        )

    with services["batch"]._connect() as connection:
        state = connection.execute(
            """
            SELECT last_batch_id, version, active
            FROM ingestion_source_state
            WHERE source_group = ? AND source_id = ?
            """,
            ("group-one", "source-001"),
        ).fetchone()

    assert state["last_batch_id"] == "batch-owner"
    assert state["version"] == 1
    assert state["active"] == 1
    assert len(services["indexing"].indexed) == 1
    assert services["batch"].get_batch_result("batch-other-owner").pending == 1


def test_changed_content_increments_source_version(services):
    run(services, "batch-001", [document()])
    result = run(
        services,
        "batch-002",
        [document(content=b"Updated document content.")],
    )

    assert result.processed == 1
    records = services["ingestion"].list_records("source-001")
    assert [record["status"] for record in records] == ["accepted", "changed"]

    with services["batch"]._connect() as connection:
        state = connection.execute(
            """
            SELECT version, content_sha256, active
            FROM ingestion_source_state
            WHERE source_group = ? AND source_id = ?
            """,
            ("group-one", "source-001"),
        ).fetchone()

    assert state["version"] == 2
    assert state["active"] == 1
    assert state["content_sha256"] == records[-1]["content_sha256"]


def test_partial_snapshot_never_withdraws_missing_sources(services):
    run(services, "batch-001", [document()])
    result = run(services, "batch-002", [], complete=False)

    assert result.withdrawn == 0
    assert services["indexing"].deleted == []


def test_complete_snapshot_withdraws_missing_owned_source(services):
    run(services, "batch-001", [document()], complete=True)
    result = run(services, "batch-002", [], complete=True)

    assert result.status == "completed"
    assert result.withdrawn == 1
    assert services["indexing"].deleted == ["source-001"]

    with services["batch"]._connect() as connection:
        state = connection.execute(
            """
            SELECT active FROM ingestion_source_state
            WHERE source_group = ? AND source_id = ?
            """,
            ("group-one", "source-001"),
        ).fetchone()

    assert state["active"] == 0


def test_other_owner_cannot_withdraw_document(services):
    run(services, "batch-001", [document()])

    with pytest.raises(PermissionDenied):
        run(
            services,
            "batch-002",
            [],
            token=services["other_token"],
            complete=True,
        )

    assert services["indexing"].deleted == []


def test_mixed_ownership_withdrawal_fails_before_any_deletion(services):
    run(services, "batch-owner", [document()])
    run(
        services,
        "batch-other-owner",
        [document("source-002", b"Another owner's document.")],
        token=services["other_token"],
    )

    with pytest.raises(PermissionDenied):
        run(services, "batch-withdraw-all", [], complete=True)

    assert services["indexing"].deleted == []
    with services["batch"]._connect() as connection:
        states = connection.execute(
            """
            SELECT source_id, active FROM ingestion_source_state
            WHERE source_group = ? ORDER BY source_id
            """,
            ("group-one",),
        ).fetchall()

    assert [(row["source_id"], row["active"]) for row in states] == [
        ("source-001", 1),
        ("source-002", 1),
    ]


def test_unregistered_source_state_fails_closed_on_withdrawal(services):
    with services["batch"]._connect() as connection:
        connection.execute(
            """
            INSERT INTO ingestion_source_state (
                source_group, source_id, content_sha256,
                version, active, last_batch_id
            ) VALUES (?, ?, ?, ?, 1, ?)
            """,
            ("group-one", "orphan-source", "0" * 64, 1, "seed"),
        )

    with pytest.raises(PermissionError, match="without verified ownership"):
        run(services, "batch-001", [], complete=True)

    assert services["indexing"].deleted == []


def test_interrupted_indexing_can_resume_from_persisted_payload(services):
    services["indexing"].fail_next = True

    with pytest.raises(RuntimeError, match="Simulated indexing interruption"):
        run(services, "batch-001", [document()])

    assert len(services["ingestion"].list_records("source-001")) == 1
    assert services["batch"].get_batch_result("batch-001").pending == 1

    resumed = run(services, "batch-001", [document()])

    assert resumed.status == "completed"
    assert resumed.processed == 1
    assert resumed.pending == 0
    assert len(services["ingestion"].list_records("source-001")) == 1
    assert len(services["indexing"].indexed) == 1


def test_crash_after_ingestion_commit_recovers_same_record(services, monkeypatch):
    original_ingest = services["ingestion"].ingest_bytes
    interrupted = False

    def ingest_then_interrupt(**kwargs):
        nonlocal interrupted
        result = original_ingest(**kwargs)
        if not interrupted:
            interrupted = True
            raise RuntimeError("Simulated crash before batch checkpoint.")
        return result

    monkeypatch.setattr(services["ingestion"], "ingest_bytes", ingest_then_interrupt)

    with pytest.raises(RuntimeError, match="before batch checkpoint"):
        run(services, "batch-crash-window", [document()])

    first_records = services["ingestion"].list_records("source-001")
    assert len(first_records) == 1

    with services["batch"]._connect() as connection:
        item = connection.execute(
            """
            SELECT record_id, status FROM ingestion_batch_items
            WHERE batch_id = ? AND source_id = ?
            """,
            ("batch-crash-window", "source-001"),
        ).fetchone()

    assert item["record_id"] is None
    assert item["status"] == "failed"

    resumed = run(services, "batch-crash-window", [document()])

    second_records = services["ingestion"].list_records("source-001")
    assert resumed.status == "completed"
    assert len(second_records) == 1
    assert second_records[0]["record_id"] == first_records[0]["record_id"]
    assert services["indexing"].indexed == [first_records[0]["record_id"]]


def test_batch_id_cannot_be_reused_with_different_manifest(services):
    run(services, "batch-001", [document()])

    with pytest.raises(ValueError, match="different manifest or scope"):
        run(
            services,
            "batch-001",
            [document(content=b"Different content.")],
        )


def test_duplicate_source_ids_in_manifest_are_rejected(services):
    with pytest.raises(ValueError, match="Duplicate source ID"):
        run(
            services,
            "batch-001",
            [document(), document()],
        )


def test_invalid_credentials_are_rejected(services):
    with pytest.raises(AuthenticationError):
        run(services, "batch-001", [document()], token="invalid-token")

    assert services["ingestion"].list_records() == []


def test_completed_batch_is_idempotent(services):
    first = run(services, "batch-001", [document()])
    second = run(services, "batch-001", [document()])

    assert first == second
    assert len(services["ingestion"].list_records("source-001")) == 1
    assert len(services["indexing"].indexed) == 1


def test_failed_batch_item_is_isolated_and_resumes_without_changing_accepted_data(
    services,
):
    initial = run(services, "batch-initial", [document()])
    accepted_before = services["ingestion"].list_records("source-001")
    assert initial.status == "completed"
    assert len(accepted_before) == 1

    services["indexing"].fail_next = True
    manifest = [
        document(),
        document("source-002", b"Second document."),
    ]

    with pytest.raises(RuntimeError, match="Simulated indexing interruption"):
        run(services, "batch-recovery", manifest)

    with services["batch"]._connect() as connection:
        items = {
            row["source_id"]: dict(row)
            for row in connection.execute(
                """
                SELECT source_id, status, record_id, error
                FROM ingestion_batch_items
                WHERE batch_id = ?
                """,
                ("batch-recovery",),
            ).fetchall()
        }

    assert items["source-001"]["status"] == "unchanged"
    assert items["source-001"]["error"] is None
    assert items["source-002"]["status"] == "failed"
    assert "Simulated indexing interruption" in items["source-002"]["error"]
    assert items["source-002"]["record_id"] is not None

    accepted_after_failure = services["ingestion"].list_records("source-001")
    assert accepted_after_failure == accepted_before
    assert services["indexing"].indexed == [accepted_before[0]["record_id"]]

    resumed = run(services, "batch-recovery", manifest)

    assert resumed.status == "completed"
    assert resumed.pending == 0
    assert services["ingestion"].list_records("source-001") == accepted_before
    assert len(services["ingestion"].list_records()) == 2
    assert len(services["indexing"].indexed) == 2
    assert services["indexing"].indexed[0] == accepted_before[0]["record_id"]
    assert services["indexing"].indexed[1] == items["source-002"]["record_id"]


def _register_optional_batch_schema(batch, version="1.1.0"):
    original = batch.schema_registry.get("document-batch", "1.0.0").schema
    evolved = DatasetSchema(
        name=original.name,
        fields=original.fields + (FieldRule("source_category", str, required=False),),
        key_fields=original.key_fields,
        allow_extra_fields=original.allow_extra_fields,
    )
    return batch.schema_registry.register(evolved, version)


def _run_with_schema(services, batch_id, documents, version="1.0.0"):
    return services["batch"].run_batch(
        batch_id=batch_id,
        source_group="group-one",
        credential=services["owner_token"],
        documents=documents,
        schema_name="document-batch",
        schema_version=version,
    )


def test_batch_persists_registered_schema_identity(services):
    _register_optional_batch_schema(services["batch"])

    result = _run_with_schema(services, "batch-schema-110", [document()], "1.1.0")

    assert result.status == "completed"
    with services["batch"]._connect() as connection:
        row = connection.execute(
            """
            SELECT manifest_version, schema_name, schema_version
            FROM ingestion_batches WHERE batch_id = ?
            """,
            ("batch-schema-110",),
        ).fetchone()

    assert row["manifest_version"] == 2
    assert row["schema_name"] == "document-batch"
    assert row["schema_version"] == "1.1.0"


def test_batch_cannot_resume_with_a_different_schema_version(services):
    _run_with_schema(services, "batch-schema-pinned", [document()])
    _register_optional_batch_schema(services["batch"])

    with pytest.raises(ValueError, match="different manifest or scope"):
        _run_with_schema(services, "batch-schema-pinned", [document()], "1.1.0")


def test_unknown_schema_is_rejected_before_checkpoint_creation(services):
    with pytest.raises(KeyError, match="Unknown schema version"):
        _run_with_schema(services, "batch-unknown-schema", [document()], "9.9.9")

    with services["batch"]._connect() as connection:
        row = connection.execute(
            "SELECT batch_id FROM ingestion_batches WHERE batch_id = ?",
            ("batch-unknown-schema",),
        ).fetchone()

    assert row is None


def test_failed_batch_retains_schema_and_recovers_from_same_version(services):
    _register_optional_batch_schema(services["batch"])
    services["indexing"].fail_next = True

    with pytest.raises(RuntimeError, match="Simulated indexing interruption"):
        _run_with_schema(services, "batch-schema-recovery", [document()], "1.1.0")

    with services["batch"]._connect() as connection:
        row = connection.execute(
            """
            SELECT manifest_version, schema_name, schema_version, status
            FROM ingestion_batches WHERE batch_id = ?
            """,
            ("batch-schema-recovery",),
        ).fetchone()

    assert row["manifest_version"] == 2
    assert row["schema_name"] == "document-batch"
    assert row["schema_version"] == "1.1.0"
    assert row["status"] == "running"

    with pytest.raises(ValueError, match="different manifest or scope"):
        _run_with_schema(services, "batch-schema-recovery", [document()], "1.0.0")

    recovered = _run_with_schema(services, "batch-schema-recovery", [document()], "1.1.0")
    assert recovered.status == "completed"
    assert recovered.pending == 0


def test_legacy_batch_database_migrates_without_losing_checkpoint(services, tmp_path):
    database = tmp_path / "legacy" / "batches.sqlite3"
    database.parent.mkdir(parents=True)

    manifest_digest = BatchIngestionService._manifest_digest([document()])

    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE ingestion_batches (
                batch_id TEXT PRIMARY KEY,
                source_group TEXT NOT NULL,
                manifest_sha256 TEXT NOT NULL,
                complete_snapshot INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO ingestion_batches (
                batch_id, source_group, manifest_sha256,
                complete_snapshot, status
            ) VALUES (?, ?, ?, 0, 'completed')
            """,
            ("legacy-batch-001", "group-one", manifest_digest),
        )

    migrated = BatchIngestionService(
        services["batch"].authorized_ingestion,
        services["indexing"],
        database,
    )

    result = migrated.run_batch(
        batch_id="legacy-batch-001",
        source_group="group-one",
        credential=services["owner_token"],
        documents=[document()],
    )

    assert result.batch_id == "legacy-batch-001"
    assert result.status == "completed"

    with migrated._connect() as connection:
        row = connection.execute(
            """
            SELECT manifest_version, schema_name, schema_version,
                   manifest_sha256
            FROM ingestion_batches WHERE batch_id = ?
            """,
            ("legacy-batch-001",),
        ).fetchone()

    assert row["manifest_version"] == 2
    assert row["schema_name"] == "document-batch"
    assert row["schema_version"] == "1.0.0"
    assert row["manifest_sha256"] != manifest_digest
    assert migrated.schema_registry.get("document-batch", "1.0.0").version == "1.0.0"


def test_monitoring_records_batch_interruption_and_recovery(services, tmp_path):
    from enterprise_ai_data.monitoring import MonitoringService

    monitoring = MonitoringService(tmp_path / "monitoring.sqlite3")
    services["batch"].monitoring = monitoring
    services["indexing"].fail_next = True

    with pytest.raises(RuntimeError, match="Simulated indexing interruption"):
        run(services, "batch-monitoring-001", [document()])

    interrupted = monitoring.summary()
    assert interrupted["failures"] == 1
    assert interrupted["components"][0]["component"] == "ingestion"
    assert interrupted["latest_failures"][0]["operation"] == "batch"

    resumed = run(services, "batch-monitoring-001", [document()])

    assert resumed.status == "completed"
    assert resumed.pending == 0

    recovered = monitoring.summary()
    assert recovered["total_events"] == 2
    assert recovered["successes"] == 1
    assert recovered["failures"] == 1
