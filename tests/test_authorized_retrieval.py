"""Tests proving authorization is enforced before retrieval."""

import asyncio
from types import SimpleNamespace

import pytest

from enterprise_ai_data.authorization import (
    AuthenticationError,
    DocumentAuthorizationService,
)
from enterprise_ai_data.authorized_retrieval import AuthorizedRetrievalService
from enterprise_ai_data.grounding import GroundedAnswerService
from enterprise_ai_data.retrieval import (
    RetrievalResponse,
    RetrievalService,
    RetrievalTrace,
    RetrievedChunk,
)


class FakeRetrieval:
    def __init__(self):
        self.calls = []

    def retrieve(self, query, *, allowed_source_ids):
        self.calls.append((query, allowed_source_ids))
        return "retrieval-result"


@pytest.fixture
def environment(tmp_path):
    auth = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    owner_token = auth.create_principal("owner")
    user_token = auth.create_principal("user")
    other_token = auth.create_principal("other")

    owner = auth.authenticate(owner_token)
    auth.register_document("private-document", "owner")
    auth.register_document("shared-document", "owner")
    auth.grant_user_read(owner, "shared-document", "user")

    retrieval = FakeRetrieval()
    service = AuthorizedRetrievalService(auth, retrieval)

    return service, retrieval, owner_token, user_token, other_token


def test_retrieval_receives_only_documents_owned_by_principal(environment):
    service, retrieval, _, user_token, _ = environment

    result = service.retrieve("policy query", credential=user_token)

    assert result == "retrieval-result"
    assert retrieval.calls == [("policy query", ("shared-document",))]


def test_requested_source_ids_cannot_expand_permissions(environment):
    service, retrieval, _, user_token, _ = environment

    service.retrieve(
        "policy query",
        credential=user_token,
        requested_source_ids=["private-document", "shared-document"],
    )

    assert retrieval.calls == [("policy query", ("shared-document",))]


def test_requested_scope_can_narrow_permissions(environment):
    service, retrieval, _, user_token, _ = environment

    service.retrieve(
        "policy query",
        credential=user_token,
        requested_source_ids=["private-document"],
    )

    assert retrieval.calls == [("policy query", ())]


def test_invalid_credential_never_reaches_retrieval(environment):
    service, retrieval, _, _, _ = environment

    with pytest.raises(AuthenticationError):
        service.retrieve("policy query", credential="invalid-token")

    assert retrieval.calls == []


def test_owner_can_retrieve_owned_documents(environment):
    service, retrieval, owner_token, _, _ = environment

    service.retrieve("policy query", credential=owner_token)

    assert retrieval.calls == [("policy query", ("private-document", "shared-document"))]


def test_unrelated_principal_gets_empty_retrieval_scope(environment):
    service, retrieval, _, _, other_token = environment

    service.retrieve("policy query", credential=other_token)

    assert retrieval.calls == [("policy query", ())]


def test_unauthorized_document_never_reaches_grounded_answer_generation(tmp_path):
    authorization = DocumentAuthorizationService(tmp_path / "authorization.sqlite3")
    authorization.create_principal("owner")
    unrelated_token = authorization.create_principal("unrelated-reader")
    authorization.register_document("private-document", "owner")

    class ScopeAwareRetrieval:
        allowed_source_ids = None

        def retrieve(self, query, *, allowed_source_ids):
            self.allowed_source_ids = allowed_source_ids
            if "private-document" not in allowed_source_ids:
                return RetrievalResponse(
                    results=(),
                    trace=RetrievalTrace(
                        candidates_considered=0,
                        selected_source_ids=(),
                        selected_chunk_ids=(),
                    ),
                )

            chunk = RetrievedChunk(
                source_id="private-document",
                record_id="private-record",
                chunk_id="private-chunk",
                chunk_index=0,
                text="CONFIDENTIAL-PRIVATE-DOCUMENT-CONTENT",
                section_heading="Confidential",
                semantic_score=1.0,
                lexical_score=1.0,
                relevance_score=1.0,
            )
            return RetrievalResponse(
                results=(chunk,),
                trace=RetrievalTrace(
                    candidates_considered=1,
                    selected_source_ids=("private-document",),
                    selected_chunk_ids=("private-chunk",),
                ),
            )

    retrieval = ScopeAwareRetrieval()
    authorized = AuthorizedRetrievalService(authorization, retrieval)

    result = authorized.retrieve(
        "retrieve private document",
        credential=unrelated_token,
        requested_source_ids=["private-document"],
    )

    # An object without generate() makes any accidental model invocation fail.
    answer = asyncio.run(GroundedAnswerService(object()).answer("Summarize the document", result))

    assert retrieval.allowed_source_ids == ()
    assert result.results == ()
    assert answer.status == "insufficient_evidence"


def test_retrieval_preserves_document_version_provenance():
    class FakeEmbeddings:
        def embed(self, texts):
            assert texts == ["security policy"]
            return [[0.1, 0.2]]

    class FakeVectorStore:
        def search(self, query_vector, *, limit, allowed_source_ids):
            assert query_vector == [0.1, 0.2]
            assert allowed_source_ids == ("source-1",)
            return [
                SimpleNamespace(
                    score=0.99,
                    payload={
                        "text": "security policy controls",
                        "source_id": "source-1",
                        "record_id": "record-1",
                        "chunk_id": "chunk-1",
                        "chunk_index": 0,
                        "section_heading": "Access Control",
                        "content_sha256": "a" * 64,
                        "parser_version": "parser-1",
                        "contract_version": "contract-1",
                        "chunking_version": "chunker-1",
                    },
                )
            ]

    service = RetrievalService(FakeEmbeddings(), FakeVectorStore())
    result = service.retrieve(
        "security policy",
        allowed_source_ids=("source-1",),
    )

    assert len(result.results) == 1
    chunk = result.results[0]
    assert chunk.content_sha256 == "a" * 64
    assert chunk.parser_version == "parser-1"
    assert chunk.contract_version == "contract-1"
    assert chunk.chunking_version == "chunker-1"
