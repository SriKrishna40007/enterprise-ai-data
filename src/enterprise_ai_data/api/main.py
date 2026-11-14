"""FastAPI application with lifecycle, validation and security boundaries."""

import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from enterprise_ai_data.config import get_settings


class JsonFormatter(logging.Formatter):
    """Render application log records as structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": self.formatTime(record, self.datefmt),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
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
    application.state.ready = True
    logging.getLogger(__name__).info("Application started")
    try:
        yield
    finally:
        application.state.ready = False
        logging.getLogger(__name__).info("Application stopped")


app = FastAPI(
    title="Enterprise AI and Data",
    description="Local-first AI, retrieval and data engineering platform",
    version="0.1.0",
    lifespan=lifespan,
)
app.state.ready = True


class QueryValidationRequest(BaseModel):
    """Input contract for validating a future query request."""

    query: str = Field(min_length=1, max_length=4000)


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
    """Attach a unique request identifier to logs and responses."""
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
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
                "details": details,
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
    return error_response(
        request,
        exc.status_code,
        "HTTP_ERROR",
        str(exc.detail),
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger(__name__).exception("Unhandled application error")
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
