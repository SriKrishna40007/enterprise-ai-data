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

## Model provider integration (B04)

The model layer exposes a provider-independent asynchronous inference contract.

Supported providers:

- **Ollama:** local inference through the Ollama HTTP API.
- **Mock:** deterministic prompt-echo responses for tests and demonstrations.

Provider selection is explicit. Unsupported provider names fail application
initialization; there is no silent provider fallback.

### Configuration

The application reads process environment variables directly. `.env.example`
documents the settings but is not automatically loaded.

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_PROVIDER` | `ollama` | Select `ollama` or `mock` |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local Ollama server |
| `OLLAMA_MODEL` | `llama3.2:3b` | Default inference model |
| `OLLAMA_TIMEOUT_SECONDS` | `60` | Inference timeout |
| `API_AUTH_TOKEN` | Unset | Bearer token for protected routes |

### Run with the mock provider

The mock provider requires no model download or external AI service. It returns
a deterministic response containing the supplied prompt. It is intended for
testing and integration demonstrations, not natural-language inference.

```bash
cd /d/Career-Projects/enterprise-ai-data
source .venv/Scripts/activate

export MODEL_PROVIDER=mock
export API_AUTH_TOKEN='set-a-private-local-token'

python -m uvicorn enterprise_ai_data.api.main:app \
  --reload --host 127.0.0.1 --port 8000

```

### Run with local Ollama inference

Ollama provides local model inference without a paid AI API. The configured default model is `llama3.2:3b`.

Download the model once with `ollama pull llama3.2:3b`.

Set `MODEL_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://127.0.0.1:11434`, `OLLAMA_MODEL=llama3.2:3b`, `OLLAMA_TIMEOUT_SECONDS=60`, and a private `API_AUTH_TOKEN` in the Git Bash environment.

Start the API from the project virtual environment with `python -m uvicorn enterprise_ai_data.api.main:app --reload --host 127.0.0.1 --port 8000`.

Send authenticated generation requests to `POST /api/v1/models/generate` using the bearer token and a JSON request body.

### B04 validation

Run `python -m pytest -q`, `python -m ruff check .`, `python -m ruff format --check .`, and `git diff --check` from the project virtual environment.

Do not commit real credentials, local model data, or generated validation artifacts.

## B06 — Chunking, embeddings and indexing

B06 extends B05 ingestion with configurable token-aware chunking, local
Sentence Transformers embeddings and persistent local Qdrant indexing.
The model is acquired explicitly; normal application startup and automated
tests do not download model weights.

See [the B06 implementation contract](docs/B06-CHUNKING-EMBEDDINGS-INDEXING.md)
for dependency installation, storage boundaries, metadata lineage and
acceptance criteria.
