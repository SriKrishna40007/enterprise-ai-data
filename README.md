# Enterprise AI & Data Engineering Platform

Version: 1.0.0 target
Status: Foundation implementation
Implementation start: 12 November 2026

## Objective
Build a local-first enterprise AI and data platform demonstrating secure document ingestion, retrieval-augmented generation, agent workflows with human approval, AI security, data engineering, a Bronze/Silver/Gold lakehouse, lineage, evaluation and analytics.

## Technology baseline
Python 3.13, FastAPI, Ollama, sentence-transformers, Qdrant, SQLite, DuckDB, PySpark local mode, Parquet, pytest and GitHub Actions.

## Acceptance demonstration
An authorised user must receive a grounded company-policy answer with verifiable citations. Unauthorised access must be denied, unsupported questions must be handled safely, restricted actions must require approval and the request must be traceable to its source data.

## Repository structure
The initial application, API, configuration, tests, documentation and Bronze/Silver/Gold data directories are established. Feature acceptance remains governed by the detailed checklist.

## Constraints
- Local inference and local data processing.
- No paid AI API requirement for the core demonstration.
- PySpark uses a local JVM runtime; no Java application-development scope.
- Sensitive data must not leak through retrieval, model context, tools or logs.
- Evaluation and demonstrations must be reproducible.
- Every accepted milestone requires tests, evidence, documentation and a verified Git checkpoint.

## Programme controls
See the sibling master-control repository for the authoritative checklist, architecture baseline, decisions, progress dashboard and release tracker.

## API foundation

- `GET /health` reports process health.
- `GET /ready` reports application readiness.
- `POST /api/v1/queries/validate` validates query input; it does not execute a model or retrieval pipeline yet.
- Protected routes require `Authorization: Bearer <token>`.
- Configure `API_AUTH_TOKEN` through the local environment. If it is unset, protected routes fail closed with HTTP 503.
- API errors use a consistent JSON envelope and responses include an `X-Request-ID` header.
- Never commit a real API token or put one in `.env.example`.
