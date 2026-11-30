"""Credential-verified document authorization enforced before retrieval."""

from __future__ import annotations

from collections.abc import Sequence

from enterprise_ai_data.authorization import DocumentAuthorizationService
from enterprise_ai_data.retrieval import RetrievalResponse, RetrievalService


class AuthorizedRetrievalService:
    """Authenticate each request and derive its retrieval scope server-side."""

    def __init__(
        self,
        authorization: DocumentAuthorizationService,
        retrieval: RetrievalService,
    ) -> None:
        self.authorization = authorization
        self.retrieval = retrieval

    def retrieve(
        self,
        query: str,
        *,
        credential: str,
        requested_source_ids: Sequence[str] | None = None,
    ) -> RetrievalResponse:
        """Retrieve only documents authorized for the credential's principal.

        Caller-supplied source IDs are optional narrowing constraints. They
        are never treated as evidence of permission.
        """
        principal = self.authorization.authenticate(credential)
        permitted_source_ids = self.authorization.authorized_source_ids(
            principal,
            requested_source_ids,
        )

        return self.retrieval.retrieve(
            query,
            allowed_source_ids=permitted_source_ids,
        )
