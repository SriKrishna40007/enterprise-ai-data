"""Security tests for credential-verified document ingestion."""

import pytest

from enterprise_ai_data.authorization import (
    AuthenticationError,
    DocumentAuthorizationService,
    PermissionDenied,
)
from enterprise_ai_data.authorized_ingestion import AuthorizedIngestionService
from enterprise_ai_data.ingestion import DocumentIngestionService


@pytest.fixture
def setup_services(tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "security" / "auth.sqlite3")
    owner_token = authorization.create_principal("owner")
    other_token = authorization.create_principal("other")

    ingestion = DocumentIngestionService(tmp_path / "data")
    service = AuthorizedIngestionService(authorization, ingestion)

    return authorization, service, ingestion, owner_token, other_token


def upload(service, token, source_id="source-001", content=b"Private document."):
    return service.ingest_bytes(
        credential=token,
        source_id=source_id,
        filename="notes.txt",
        content=content,
        declared_media_type="text/plain",
    )


def test_successful_ingestion_registers_owner(setup_services):
    authorization, service, _, owner_token, _ = setup_services

    result = upload(service, owner_token)

    assert result.status == "accepted"
    owner = authorization.authenticate(owner_token)
    assert authorization.authorized_source_ids(owner) == ("source-001",)


def test_rejected_ingestion_releases_new_ownership(setup_services):
    authorization, service, _, owner_token, other_token = setup_services

    result = service.ingest_bytes(
        credential=owner_token,
        source_id="source-rejected",
        filename="document.pdf",
        content=b"%PDF-1.7",
    )

    assert result.status == "rejected"
    owner = authorization.authenticate(owner_token)
    assert authorization.authorized_source_ids(owner) == ()

    retry = upload(service, other_token, "source-rejected")
    assert retry.status == "accepted"


def test_another_user_cannot_take_over_existing_document(setup_services):
    authorization, service, ingestion, owner_token, other_token = setup_services

    first = upload(service, owner_token)
    assert first.status == "accepted"

    with pytest.raises(PermissionDenied):
        upload(service, other_token, content=b"Attempted takeover.")

    assert len(ingestion.list_records("source-001")) == 1
    owner = authorization.authenticate(owner_token)
    assert authorization.authorized_source_ids(owner) == ("source-001",)


def test_invalid_credential_never_reaches_ingestion(setup_services):
    _, service, ingestion, _, _ = setup_services

    with pytest.raises(AuthenticationError):
        upload(service, "invalid-credential")

    assert ingestion.list_records() == []


def test_existing_owner_can_update_document_without_losing_ownership(
    setup_services,
):
    authorization, service, _, owner_token, other_token = setup_services

    first = upload(service, owner_token)
    second = upload(
        service,
        owner_token,
        content=b"Updated document content.",
    )

    assert first.status == "accepted"
    assert second.status == "changed"

    with pytest.raises(PermissionDenied):
        upload(service, other_token, content=b"Unauthorized update.")

    owner = authorization.authenticate(owner_token)
    assert authorization.authorized_source_ids(owner) == ("source-001",)
