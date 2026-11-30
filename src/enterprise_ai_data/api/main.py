"""FastAPI application with lifecycle, validation and security boundaries."""

import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from enterprise_ai_data.approvals import (
    ApprovalDeniedError,
    ApprovalNotFoundError,
    ApprovalService,
)
from enterprise_ai_data.audit import AuditIntegrityError, AuditService
from enterprise_ai_data.authorization import (
    AuthenticationError,
    DocumentAuthorizationService,
    PermissionDenied,
)
from enterprise_ai_data.authorized_ingestion import AuthorizedIngestionService
from enterprise_ai_data.authorized_retrieval import AuthorizedRetrievalService
from enterprise_ai_data.config import get_settings
from enterprise_ai_data.data_protection import redact_sensitive_data, redact_sensitive_text
from enterprise_ai_data.embeddings import LocalEmbeddingService
from enterprise_ai_data.grounding import GroundedAnswerService
from enterprise_ai_data.indexing import DocumentIndexingService
from enterprise_ai_data.ingestion import DocumentIngestionService
from enterprise_ai_data.models import (
    ModelRequest,
    ModelResponseError,
    ModelTimeoutError,
    ProviderUnavailableError,
)
from enterprise_ai_data.models.contracts import ModelProviderError
from enterprise_ai_data.models.factory import create_provider
from enterprise_ai_data.monitoring import MonitoringService
from enterprise_ai_data.retrieval import RetrievalService
from enterprise_ai_data.vector_store import QdrantVectorStore


class JsonFormatter(logging.Formatter):
    """Render application log records as structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": self.formatTime(record, self.datefmt),
                "level": record.levelname,
                "logger": record.name,
                "message": redact_sensitive_text(record.getMessage()),
            }
        )


def configure_logging(level: str) -> None:
    """Configure consistent structured application logging."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level, logging.INFO))


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Initialize and close application-level resources."""
    settings = get_settings()
    configure_logging(settings.log_level)
    application.state.ready = False
    application.state.model_provider = None

    try:
        application.state.model_provider = create_provider(settings)
        application.state.ready = True
        logging.getLogger(__name__).info("Application started")
        yield
    finally:
        application.state.ready = False
        application.state.model_provider = None
        logging.getLogger(__name__).info("Application stopped")


app = FastAPI(
    title="Enterprise AI and Data",
    description="Local-first AI, retrieval and data engineering platform",
    version="0.1.0",
    lifespan=lifespan,
)
app.state.ready = True
app.state.model_provider = None


class QueryValidationRequest(BaseModel):
    """Input contract for validating a future query request."""

    query: str = Field(min_length=1, max_length=4000)


class GenerateRequest(BaseModel):
    """Validated input contract for model inference."""

    prompt: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    system_prompt: str | None = Field(default=None, max_length=4000)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=1024, gt=0)
    options: dict[str, Any] = Field(default_factory=dict)


def require_api_token(authorization: str | None = Header(default=None)) -> None:
    """Require a configured bearer token; deny access when unconfigured."""
    expected = get_settings().api_auth_token
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail="API authentication is not configured",
        )

    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing credentials")


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Attach a request ID and record a privacy-safe request lifecycle."""
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id

    try:
        _record_audit(
            request,
            "request.started",
            metadata={
                "method": request.method,
                "path": request.url.path,
            },
        )
    except Exception as exc:
        logging.getLogger(__name__).error(
            "Audit start event could not be persisted request_id=%s error_type=%s",
            request_id,
            type(exc).__name__,
        )

    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        try:
            _monitoring_service(request).record_event(
                component="api",
                operation=f"{request.method.upper()} {request.url.path}",
                status="failure",
                duration_ms=(time.perf_counter() - started) * 1000,
                request_id=request_id,
                metadata={
                    "status_code": 500,
                    "error_type": type(exc).__name__,
                },
            )
        except Exception as monitoring_error:
            logging.getLogger(__name__).error(
                "Monitoring failure event could not be persisted request_id=%s error_type=%s",
                request_id,
                type(monitoring_error).__name__,
            )
        raise

    try:
        _monitoring_service(request).record_request(
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=(time.perf_counter() - started) * 1000,
            request_id=request_id,
        )
    except Exception as monitoring_error:
        logging.getLogger(__name__).error(
            "Monitoring request event could not be persisted request_id=%s error_type=%s",
            request_id,
            type(monitoring_error).__name__,
        )

    if response.status_code in (401, 403):
        try:
            _record_audit(
                request,
                "authorization.denied",
                authorization_decision="deny",
                metadata={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                },
            )
        except Exception as exc:
            logging.getLogger(__name__).error(
                "Audit denial event could not be persisted request_id=%s error_type=%s",
                request_id,
                type(exc).__name__,
            )

    try:
        _record_audit(
            request,
            "request.completed",
            metadata={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
            },
        )
    except Exception as exc:
        logging.getLogger(__name__).error(
            "Audit completion event could not be persisted request_id=%s error_type=%s",
            request_id,
            type(exc).__name__,
        )

    response.headers["X-Request-ID"] = request_id
    return response


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
) -> JSONResponse:
    """Build a consistent API error response."""
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": redact_sensitive_data(details),
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(
        request,
        422,
        "VALIDATION_ERROR",
        "Request validation failed",
        [
            {
                "location": error["loc"],
                "message": error["msg"],
                "type": error["type"],
            }
            for error in exc.errors()
        ],
    )


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    safe_message = (
        redact_sensitive_text(exc.detail)
        if isinstance(exc.detail, str)
        else "Request could not be completed"
    )
    return error_response(
        request,
        exc.status_code,
        "HTTP_ERROR",
        safe_message,
        redact_sensitive_data(exc.detail),
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger(__name__).error(
        "Unhandled application error type=%s request_id=%s",
        type(exc).__name__,
        getattr(request.state, "request_id", None),
    )
    return error_response(
        request,
        500,
        "INTERNAL_ERROR",
        "An unexpected error occurred",
    )


@app.get("/health", tags=["operations"])
def health_check() -> dict[str, str]:
    """Report process health without checking dependencies."""
    return {"status": "ok", "service": "enterprise-ai-data"}


@app.get(
    "/ops/metrics",
    tags=["operations"],
    dependencies=[Depends(require_api_token)],
)
def operational_metrics(request: Request) -> dict[str, Any]:
    """Return local operational metrics to an authenticated operator."""
    return _monitoring_service(request).summary()


@app.get("/ready", tags=["operations"])
def readiness_check(request: Request) -> dict[str, str]:
    """Report whether application initialization has completed."""
    if not request.app.state.ready:
        raise HTTPException(status_code=503, detail="Application is not ready")
    return {"status": "ready", "service": "enterprise-ai-data"}


@app.post(
    "/api/v1/queries/validate",
    tags=["queries"],
    dependencies=[Depends(require_api_token)],
)
def validate_query(payload: QueryValidationRequest) -> dict[str, Any]:
    """Validate query input without executing model or retrieval work."""
    return {
        "valid": True,
        "query_length": len(payload.query),
        "execution": "not_implemented",
    }


@app.post(
    "/api/v1/models/generate",
    tags=["models"],
    dependencies=[Depends(require_api_token)],
)
async def generate_model_response(
    payload: GenerateRequest,
    request: Request,
) -> dict[str, Any]:
    """Generate a response using the explicitly configured model provider."""
    provider = request.app.state.model_provider
    if provider is None:
        raise HTTPException(status_code=503, detail="Model provider is not initialized")

    try:
        result = await provider.generate(
            ModelRequest(
                prompt=payload.prompt,
                model=payload.model,
                system_prompt=payload.system_prompt,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
                options=payload.options,
            )
        )
    except ModelTimeoutError as exc:
        raise HTTPException(status_code=504, detail="Model inference timed out") from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Model provider is unavailable") from exc
    except ModelResponseError as exc:
        raise HTTPException(
            status_code=502, detail="Model provider returned an invalid response"
        ) from exc
    except ModelProviderError as exc:
        raise HTTPException(status_code=502, detail="Model provider request failed") from exc

    _record_audit(
        request,
        "model.response.completed",
        metadata={
            "model": result.model,
            "provider": result.provider,
            "done": result.done,
        },
    )
    return {
        "content": result.content,
        "model": result.model,
        "provider": result.provider,
        "done": result.done,
        "metadata": result.metadata,
    }


# B12 API integration
class PrincipalCreateRequest(BaseModel):
    principal_id: str = Field(min_length=1, max_length=128)
    roles: list[str] = Field(default_factory=lambda: ["reader"])


class AnswerRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    source_ids: list[str] | None = None


class ApprovalCreateRequest(BaseModel):
    workflow_id: str = Field(min_length=1, max_length=128)
    step_id: str = Field(min_length=1, max_length=128)
    tool_name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any]
    expires_in_seconds: int = Field(default=900, strict=True, ge=1, le=86400)


class ApprovalDecisionRequest(BaseModel):
    approved: bool = Field(strict=True)


def _document_services(request: Request) -> dict[str, Any]:
    """Lazily construct local document and approval services."""
    cached = getattr(request.app.state, "document_services", None)
    if cached is not None:
        return cached

    data_dir = Path(get_settings().data_dir)
    authorization = DocumentAuthorizationService(data_dir / "authorization.sqlite3")
    ingestion = DocumentIngestionService(data_dir)

    services = {
        "authorization": authorization,
        "authorized_ingestion": AuthorizedIngestionService(authorization, ingestion),
        "approval_service": ApprovalService(data_dir / "approvals.sqlite3"),
    }
    request.app.state.document_services = services
    return services


def _indexing_service(request: Request) -> DocumentIndexingService:
    """Resolve indexing using the authorized ingestion Bronze store."""
    services = _document_services(request)
    cached = services.get("indexing_service")
    if cached is not None:
        return cached

    authorized_ingestion = services.get("authorized_ingestion")
    ingestion = getattr(authorized_ingestion, "ingestion", None)
    if ingestion is None:
        raise HTTPException(
            status_code=503,
            detail="Document indexing requires the authorized ingestion service",
        )

    model_path = os.getenv("EMBEDDING_MODEL_PATH")
    if not model_path:
        raise HTTPException(
            status_code=503,
            detail=(
                "Local embedding model is not configured. "
                "Set EMBEDDING_MODEL_PATH to an existing local model directory."
            ),
        )

    try:
        embeddings = services.get("embeddings")
        if embeddings is None:
            embeddings = LocalEmbeddingService(model_path)

        vector_store = services.get("vector_store")
        if vector_store is None:
            data_dir = Path(get_settings().data_dir)
            vector_store = QdrantVectorStore(data_dir / "qdrant")

        indexer = DocumentIndexingService(ingestion, embeddings, vector_store)
    except (FileNotFoundError, ImportError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Configured local indexing model or vector store is unavailable",
        ) from exc

    services["embeddings"] = embeddings
    services["vector_store"] = vector_store
    services["indexing_service"] = indexer
    return indexer


def _authorization_service(request: Request) -> DocumentAuthorizationService:
    services = _document_services(request)
    authorization = services.get("authorization")

    if authorization is None:
        authorized_service = services.get("authorized_ingestion") or services.get(
            "authorized_retrieval"
        )
        authorization = getattr(authorized_service, "authorization", None)

    if authorization is None:
        raise HTTPException(
            status_code=503,
            detail="Document authorization service is unavailable",
        )
    return authorization


def _approval_service(request: Request) -> ApprovalService:
    service = _document_services(request).get("approval_service")
    if service is None:
        raise HTTPException(
            status_code=503,
            detail="Approval service is unavailable",
        )
    return service


def _monitoring_service(request: Request) -> MonitoringService:
    """Resolve the local operational monitoring store."""
    service = getattr(request.app.state, "monitoring_service", None)
    if service is None:
        data_dir = Path(get_settings().data_dir)
        service = MonitoringService(data_dir / "monitoring.sqlite3")
        request.app.state.monitoring_service = service
    return service


def _audit_service(request: Request) -> AuditService:
    """Resolve the local audit store."""
    service = getattr(request.app.state, "audit_service", None)
    if service is None:
        data_dir = Path(get_settings().data_dir)
        service = AuditService(data_dir / "audit.sqlite3")
        request.app.state.audit_service = service
    return service


def _record_audit(
    request: Request,
    event_type: str,
    *,
    principal_id: str | None = None,
    authorization_decision: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Append a request-correlated event without request content."""
    _audit_service(request).append(
        request_id=request.state.request_id,
        event_type=event_type,
        principal_id=principal_id,
        authorization_decision=authorization_decision,
        metadata=metadata,
    )


def _user_credential(authorization: str | None) -> str:
    scheme, _, credential = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not credential.strip():
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing user credentials",
        )
    return credential.strip()


def _authenticated_user(
    request: Request,
    authorization: str | None,
):
    credential = _user_credential(authorization)
    try:
        principal = _authorization_service(request).authenticate(credential)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing user credentials",
        ) from exc
    return principal, credential


@app.get("/api/v1/session", tags=["identity"])
def get_session(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Return the authenticated user's minimal session identity."""
    principal, _ = _authenticated_user(request, authorization)
    return {
        "principal_id": principal.principal_id,
        "roles": list(principal.roles),
    }


def _approval_dict(approval: Any) -> dict[str, Any]:
    result = asdict(approval)
    result["status"] = approval.status.value
    return result


def _answer_services(request: Request) -> tuple[Any, Any]:
    """Resolve retrieval lazily; never download or acquire model weights."""
    services = _document_services(request)
    authorized_retrieval = services.get("authorized_retrieval")
    grounding = services.get("grounding")

    if authorized_retrieval is not None and grounding is not None:
        return authorized_retrieval, grounding

    model_path = os.getenv("EMBEDDING_MODEL_PATH")
    if not model_path:
        raise HTTPException(
            status_code=503,
            detail=(
                "Local embedding model is not configured. "
                "Set EMBEDDING_MODEL_PATH to an existing local model directory."
            ),
        )

    provider = request.app.state.model_provider
    if provider is None:
        raise HTTPException(
            status_code=503,
            detail="Model provider is not initialized",
        )

    try:
        embeddings = services.get("embeddings") or LocalEmbeddingService(model_path)
        data_dir = Path(get_settings().data_dir)
        vector_store = services.get("vector_store") or QdrantVectorStore(data_dir / "qdrant")
        retrieval = RetrievalService(embeddings, vector_store)
        authorized_retrieval = AuthorizedRetrievalService(
            _authorization_service(request), retrieval
        )
        grounding = GroundedAnswerService(provider)
    except (FileNotFoundError, ImportError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Configured local retrieval model or dependencies are unavailable",
        ) from exc

    services["embeddings"] = embeddings
    services["vector_store"] = vector_store
    services["authorized_retrieval"] = authorized_retrieval
    services["grounding"] = grounding
    return authorized_retrieval, grounding


@app.post(
    "/api/v1/admin/principals",
    tags=["identity"],
    dependencies=[Depends(require_api_token)],
)
def provision_principal(
    payload: PrincipalCreateRequest,
    request: Request,
) -> dict[str, str]:
    """Provision a user credential using the separate service token."""
    try:
        credential = _authorization_service(request).create_principal(
            payload.principal_id,
            payload.roles,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Principal ID already exists",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _record_audit(
        request,
        "identity.principal.provisioned",
        principal_id=payload.principal_id,
        authorization_decision="allow",
        metadata={"roles": payload.roles},
    )
    return {
        "principal_id": payload.principal_id,
        "credential": credential,
    }


@app.post("/api/v1/documents/{source_id}/ingest", tags=["documents"])
async def ingest_document(
    source_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    x_filename: str | None = Header(default=None),
) -> dict[str, Any]:
    """Ingest a document under the authenticated user's ownership."""
    principal, credential = _authenticated_user(request, authorization)
    _record_audit(
        request,
        "authorization.document_ingestion",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={"source_id": source_id},
    )

    if not x_filename or not x_filename.strip():
        raise HTTPException(status_code=422, detail="X-Filename header is required")

    service = _document_services(request).get("authorized_ingestion")
    if service is None:
        raise HTTPException(
            status_code=503,
            detail="Document ingestion service is unavailable",
        )

    try:
        with _monitoring_service(request).track(
            "ingestion",
            "authorized_document_ingestion",
            request_id=request.state.request_id,
        ):
            result = service.ingest_bytes(
                credential=credential,
                source_id=source_id,
                filename=x_filename,
                content=await request.body(),
                declared_media_type=request.headers.get("content-type"),
            )
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail="Invalid user credentials") from exc
    except PermissionDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    response = result.to_dict()
    status_value = getattr(result.status, "value", result.status)

    if status_value in {"accepted", "changed", "duplicate"}:
        try:
            with _monitoring_service(request).track(
                "indexing",
                "document_vector_indexing",
                request_id=request.state.request_id,
            ):
                index_result = _indexing_service(request).index_record(result)
        except HTTPException:
            raise
        except Exception as exc:
            logging.getLogger(__name__).exception(
                "Document indexing failed after Bronze ingestion",
                extra={"source_id": source_id, "record_id": result.record_id},
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    "Document was stored in Bronze but indexing failed. "
                    "Retry ingestion for this source after resolving the issue."
                ),
            ) from exc

        if index_result.status != "indexed":
            raise HTTPException(
                status_code=503,
                detail=(
                    "Document was stored in Bronze but was not indexed. "
                    "Retry ingestion for this source."
                ),
            )

        response["indexing"] = {
            "status": index_result.status,
            "chunk_count": index_result.chunk_count,
        }
    else:
        response["indexing"] = {
            "status": "skipped",
            "chunk_count": 0,
        }

    _record_audit(
        request,
        "document.ingestion.completed",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "source_id": source_id,
            "record_id": result.record_id,
            "parser_version": result.parser_version,
            "contract_version": result.contract_version,
            "status": str(result.status),
            "indexing_status": response["indexing"]["status"],
        },
    )
    return response


@app.post("/api/v1/answers", tags=["answers"])
async def answer_question(
    payload: AnswerRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Return an evidence-grounded answer within the user's access scope."""
    principal, credential = _authenticated_user(request, authorization)
    _record_audit(
        request,
        "authorization.answer",
        principal_id=principal.principal_id,
        authorization_decision="allow",
    )
    authorized_retrieval, grounding = _answer_services(request)

    try:
        with _monitoring_service(request).track(
            "retrieval",
            "authorized_retrieval",
            request_id=request.state.request_id,
        ):
            retrieval = authorized_retrieval.retrieve(
                payload.query,
                credential=credential,
                requested_source_ids=payload.source_ids,
            )
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail="Invalid user credentials") from exc
    except PermissionDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    trace = getattr(retrieval, "trace", None)
    _record_audit(
        request,
        "retrieval.completed",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "candidate_count": getattr(trace, "candidates_considered", len(retrieval.results)),
            "selected_source_ids": list(getattr(trace, "selected_source_ids", ()) or ()),
            "selected_chunk_ids": list(getattr(trace, "selected_chunk_ids", ()) or ()),
            "selected_documents": [
                {
                    "source_id": item.source_id,
                    "record_id": item.record_id,
                    "content_sha256": item.content_sha256,
                    "parser_version": item.parser_version,
                    "contract_version": item.contract_version,
                    "chunking_version": item.chunking_version,
                }
                for item in retrieval.results
            ],
        },
    )
    with _monitoring_service(request).track(
        "agent",
        "grounded_answer_generation",
        request_id=request.state.request_id,
    ):
        answer = await grounding.answer(payload.query, retrieval)
    _record_audit(
        request,
        "answer.completed",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "status": str(answer.status),
            "model": answer.model,
            "provider": answer.provider,
            "reason": answer.reason,
            "citations": [
                {
                    "source_id": citation.source_id,
                    "record_id": citation.record_id,
                    "chunk_id": citation.chunk_id,
                    "content_sha256": citation.content_sha256,
                    "parser_version": citation.parser_version,
                    "contract_version": citation.contract_version,
                    "chunking_version": citation.chunking_version,
                }
                for citation in answer.citations
            ],
            "injection_finding_count": len(answer.injection_findings),
        },
    )
    return asdict(answer)


@app.post("/api/v1/approvals", tags=["approvals"])
def create_approval(
    payload: ApprovalCreateRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Create an action-bound approval for the authenticated requester."""
    principal, _ = _authenticated_user(request, authorization)

    try:
        approval = _approval_service(request).request(
            workflow_id=payload.workflow_id,
            step_id=payload.step_id,
            tool_name=payload.tool_name,
            arguments=payload.arguments,
            requester=principal,
            expires_in_seconds=payload.expires_in_seconds,
        )
    except ApprovalDeniedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _record_audit(
        request,
        "approval.requested",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "approval_id": approval.approval_id,
            "workflow_id": approval.workflow_id,
            "step_id": approval.step_id,
            "tool_name": approval.tool_name,
            "action_digest": approval.action_digest,
            "status": approval.status.value,
        },
    )
    return _approval_dict(approval)


@app.get("/api/v1/approvals/{approval_id}", tags=["approvals"])
def get_approval(
    approval_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Read an approval only as its requester or an admin."""
    principal, _ = _authenticated_user(request, authorization)

    try:
        approval = _approval_service(request).get(approval_id)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Approval request not found") from exc

    if approval.requester_id != principal.principal_id and "admin" not in principal.roles:
        # Conceal the existence of another user's approval request.
        raise HTTPException(status_code=404, detail="Approval request not found")

    _record_audit(
        request,
        "approval.read",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "approval_id": approval.approval_id,
            "status": approval.status.value,
            "action_digest": approval.action_digest,
        },
    )
    return _approval_dict(approval)


@app.post("/api/v1/approvals/{approval_id}/decision", tags=["approvals"])
def decide_approval(
    approval_id: str,
    payload: ApprovalDecisionRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Allow an admin to approve or reject another user's request."""
    principal, _ = _authenticated_user(request, authorization)

    if "admin" not in principal.roles:
        raise HTTPException(
            status_code=403,
            detail="An admin role is required to decide approvals",
        )

    try:
        approval = _approval_service(request).decide(
            approval_id,
            approver=principal,
            approved=payload.approved,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Approval request not found") from exc
    except ApprovalDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    _record_audit(
        request,
        "approval.decided",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "approval_id": approval.approval_id,
            "status": approval.status.value,
            "action_digest": approval.action_digest,
            "decided_by": approval.decided_by,
        },
    )
    return _approval_dict(approval)


@app.post("/api/v1/approvals/{approval_id}/cancel", tags=["approvals"])
def cancel_approval(
    approval_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Allow the requester or an admin to cancel a pending approval."""
    principal, _ = _authenticated_user(request, authorization)

    try:
        approval = _approval_service(request).cancel(
            approval_id,
            actor=principal,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Approval request not found") from exc
    except ApprovalDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    _record_audit(
        request,
        "approval.cancelled",
        principal_id=principal.principal_id,
        authorization_decision="allow",
        metadata={
            "approval_id": approval.approval_id,
            "status": approval.status.value,
            "action_digest": approval.action_digest,
        },
    )
    return _approval_dict(approval)


# Serve the local browser workspace after API routes so API paths retain precedence.
@app.get("/api/v1/admin/audit/events", tags=["admin"], dependencies=[Depends(require_api_token)])
def admin_audit_events(
    request: Request,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Return a bounded page of privacy-conscious audit events."""
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset must be non-negative")
    service = _audit_service(request)
    events = service.list_events(limit=limit, offset=offset)
    return {
        "events": [asdict(event) for event in events],
        "total": service.count_events(),
        "limit": limit,
        "offset": offset,
    }


@app.get("/api/v1/admin/audit/verify", tags=["admin"], dependencies=[Depends(require_api_token)])
def admin_verify_audit(request: Request) -> dict[str, bool]:
    """Verify the complete audit hash chain."""
    try:
        _audit_service(request).verify_chain()
    except AuditIntegrityError as exc:
        logging.getLogger(__name__).error(
            "Audit integrity verification failed error_type=%s", type(exc).__name__
        )
        raise HTTPException(status_code=409, detail="Audit integrity verification failed") from exc
    return {"valid": True}


@app.get(
    "/api/v1/admin/monitoring/summary", tags=["admin"], dependencies=[Depends(require_api_token)]
)
def admin_monitoring_summary(request: Request) -> dict[str, Any]:
    """Return operational summary metrics to an authenticated service administrator."""
    return _monitoring_service(request).summary()


@app.get(
    "/api/v1/admin/monitoring/diagnostics",
    tags=["admin"],
    dependencies=[Depends(require_api_token)],
)
def admin_monitoring_diagnostics(request: Request) -> dict[str, Any]:
    """Return the monitoring service's privacy-safe diagnostic snapshot."""
    return _monitoring_service(request).export_diagnostics()


_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
app.mount("/", StaticFiles(directory=_STATIC_DIR, html=True), name="workspace")
