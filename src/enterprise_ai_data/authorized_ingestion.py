"""Credential-verified document ingestion with ownership enforcement."""

from __future__ import annotations

from enterprise_ai_data.authorization import DocumentAuthorizationService
from enterprise_ai_data.ingestion import DocumentIngestionService, IngestionResult


class AuthorizedIngestionService:
    """Enforce authenticated document ownership before ingestion."""

    def __init__(
        self,
        authorization: DocumentAuthorizationService,
        ingestion: DocumentIngestionService,
    ) -> None:
        self.authorization = authorization
        self.ingestion = ingestion

    def ingest_bytes(
        self,
        *,
        credential: str,
        source_id: str,
        filename: str,
        content: bytes,
        declared_media_type: str | None = None,
        record_id: str | None = None,
    ) -> IngestionResult:
        principal = self.authorization.authenticate(credential)

        already_registered = self.authorization.ensure_ingestion_allowed(
            principal,
            source_id,
        )

        if not already_registered:
            self.authorization.register_document(
                source_id,
                principal.principal_id,
            )

        result = self.ingestion.ingest_bytes(
            source_id=source_id,
            filename=filename,
            content=content,
            declared_media_type=declared_media_type,
            record_id=record_id,
        )

        if not already_registered and result.status in {"rejected", "failed"}:
            self.authorization.release_ingestion_reservation(
                principal,
                source_id,
            )

        return result
