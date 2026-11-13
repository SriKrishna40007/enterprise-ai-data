"""FastAPI application entry point."""

from fastapi import FastAPI

app = FastAPI(
    title="Enterprise AI and Data",
    description="Local-first AI, retrieval and data engineering platform",
    version="0.1.0",
)


@app.get("/health", tags=["operations"])
def health_check() -> dict[str, str]:
    """Report application process health."""
    return {"status": "ok", "service": "enterprise-ai-data"}
