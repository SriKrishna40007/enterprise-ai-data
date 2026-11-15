"""Tests for local document ingestion, provenance and duplicate handling."""

import sqlite3
from pathlib import Path

import pytest

from enterprise_ai_data.ingestion import DocumentIngestionService


@pytest.fixture
def service(tmp_path: Path) -> DocumentIngestionService:
    return DocumentIngestionService(tmp_path / "data")


def ingest(
    service: DocumentIngestionService,
    source_id: str = "source-001",
    filename: str = "notes.txt",
    content: bytes = b"Example document text.",
    media_type: str | None = None,
):
    return service.ingest_bytes(
        source_id=source_id,
        filename=filename,
        content=content,
        declared_media_type=media_type,
    )


def test_accepts_utf8_text_and_stores_original_in_bronze(service):
    result = ingest(service, media_type="text/plain")

    assert result.status == "accepted"
    assert result.extracted_text == "Example document text."
    assert result.detected_media_type == "text/plain"
    assert result.content_sha256 is not None
    assert Path(result.bronze_path).read_bytes() == b"Example document text."


def test_accepts_markdown(service):
    result = ingest(
        service,
        filename="readme.md",
        content=b"# Heading\n\nMarkdown body.",
        media_type="text/markdown",
    )

    assert result.status == "accepted"
    assert result.detected_media_type == "text/markdown"
    assert result.extracted_text == "# Heading\n\nMarkdown body."


@pytest.mark.parametrize(
    ("filename", "content", "category"),
    [
        ("document.pdf", b"%PDF-1.7", "UNSUPPORTED_FORMAT"),
        ("empty.txt", b"", "EMPTY_FILE"),
        ("invalid.txt", b"\xff\xfe", "INVALID_ENCODING"),
        ("binary.txt", b"valid\x00invalid", "MALFORMED_CONTENT"),
        ("spaces.md", b" \n\t ", "EMPTY_TEXT"),
    ],
)
def test_rejects_invalid_documents(service, filename, content, category):
    result = ingest(service, filename=filename, content=content)

    assert result.status == "rejected"
    assert result.error_category == category
    assert result.extracted_text is None


def test_rejects_file_over_size_limit(tmp_path):
    service = DocumentIngestionService(tmp_path / "data", max_file_size_bytes=4)

    result = ingest(service, content=b"12345")

    assert result.status == "rejected"
    assert result.error_category == "FILE_TOO_LARGE"


def test_rejects_declared_media_type_mismatch(service):
    result = ingest(service, filename="notes.txt", media_type="application/pdf")

    assert result.status == "rejected"
    assert result.error_category == "MEDIA_TYPE_MISMATCH"


@pytest.mark.parametrize("source_id", ["../escape", "folder/name", r"folder\\name", "", "."])
def test_rejects_unsafe_source_identifiers(service, source_id):
    result = ingest(service, source_id=source_id)

    assert result.status == "rejected"
    assert result.error_category == "INVALID_SOURCE_ID"


def test_same_source_and_same_content_is_duplicate(service):
    first = ingest(service)
    second = ingest(service)

    assert first.status == "accepted"
    assert second.status == "duplicate"
    assert second.bronze_path == first.bronze_path
    assert len(service.list_records("source-001")) == 2


def test_changed_source_content_preserves_both_versions(service):
    first = ingest(service, content=b"Version one.")
    second = ingest(service, content=b"Version two.")

    assert first.status == "accepted"
    assert second.status == "changed"
    assert first.content_sha256 != second.content_sha256
    assert Path(first.bronze_path).read_bytes() == b"Version one."
    assert Path(second.bronze_path).read_bytes() == b"Version two."
    assert len(list((service.bronze_dir / "source-001").glob("*.txt"))) == 2


def test_same_content_under_different_source_is_duplicate(service):
    first = ingest(service, source_id="source-A")
    second = ingest(service, source_id="source-B")

    assert first.status == "accepted"
    assert second.status == "duplicate"
    assert second.source_id == "source-B"
    assert second.bronze_path == first.bronze_path
    assert len(service.list_records("source-B")) == 1


def test_rejection_status_and_safe_error_are_persisted(service):
    result = ingest(service, filename="secret.pdf", content=b"PRIVATE DOCUMENT CONTENT")

    records = service.list_records("source-001")

    assert result.status == "rejected"
    assert records[0]["status"] == "rejected"
    assert records[0]["error_category"] == "UNSUPPORTED_FORMAT"
    assert "PRIVATE DOCUMENT CONTENT" not in records[0]["error_message"]


def test_metadata_records_contract_parser_timestamp_and_hash(service):
    result = ingest(service)
    record = service.list_records("source-001")[0]

    assert record["record_id"] == result.record_id
    assert record["original_filename"] == "notes.txt"
    assert record["file_size_bytes"] == len(b"Example document text.")
    assert record["content_sha256"] == result.content_sha256
    assert record["parser_version"] == "1.0"
    assert record["contract_version"] == "1.0"
    assert record["ingested_at_utc"].endswith("+00:00")


def test_failed_storage_attempt_is_recorded(tmp_path, monkeypatch):
    service = DocumentIngestionService(tmp_path / "data")

    def fail_mkdir(*args, **kwargs):
        raise OSError("sensitive internal path detail")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    result = ingest(service)

    assert result.status == "failed"
    assert result.error_category == "STORAGE_ERROR"
    assert result.error_message == ("The document could not be stored in local Bronze storage.")
    assert service.list_records("source-001")[0]["status"] == "failed"


def test_duplicate_source_identity_then_new_content_is_changed(service):
    first = ingest(service, source_id="source-A", content=b"Shared content.")
    duplicate = ingest(service, source_id="source-B", content=b"Shared content.")
    changed = ingest(service, source_id="source-B", content=b"New source-B content.")

    assert first.status == "accepted"
    assert duplicate.status == "duplicate"
    assert changed.status == "changed"
    assert changed.source_id == "source-B"
    assert Path(changed.bronze_path).read_bytes() == b"New source-B content."


@pytest.mark.parametrize(
    ("arguments", "expected_category"),
    [
        ({"source_id": 123}, "INVALID_SOURCE_ID"),
        ({"filename": 123}, "INVALID_FILENAME"),
        ({"content": "not bytes"}, "INVALID_CONTENT"),
        ({"declared_media_type": 123}, "INVALID_MEDIA_TYPE"),
    ],
)
def test_malformed_argument_types_are_safely_rejected(service, arguments, expected_category):
    defaults = {
        "source_id": "source-malformed",
        "filename": "notes.txt",
        "content": b"Valid content.",
        "declared_media_type": None,
    }
    defaults.update(arguments)

    result = service.ingest_bytes(**defaults)

    assert result.status == "rejected"
    assert result.error_category == expected_category
    assert result.extracted_text is None


def test_database_connections_are_closed(service, monkeypatch):
    import enterprise_ai_data.ingestion as ingestion

    original_connect = ingestion.sqlite3.connect
    connections = []

    def tracked_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(ingestion.sqlite3, "connect", tracked_connect)

    service.list_records()

    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        connections[0].execute("SELECT 1")
