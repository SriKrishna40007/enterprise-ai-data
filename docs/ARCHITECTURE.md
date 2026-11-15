# Enterprise AI and Data — Architecture

## Principles
- Local-first execution and privacy by default.
- No paid cloud AI services or mandatory cloud credentials.
- Independent application, tests, data and dependency management.
- CPU-conscious implementation; heavy workloads are introduced only when needed.
- External model access is explicit and configurable.

## Initial components
- `api`: FastAPI application and HTTP interfaces.
- `config`: environment-based configuration.
- `models`: local model integration assets and configuration.
- `data/bronze`: raw ingested data.
- `data/silver`: cleaned and validated data.
- `data/gold`: curated analytical data.
- `tests`: automated application and pipeline tests.

## Local execution
The API runs through Uvicorn. Ollama is the default local model provider,
but the initial API does not require a model to be running.

## Security boundaries
Secrets must not be committed. `.env.example` contains placeholders and safe
local defaults only. No remote service is contacted automatically.

## Resource constraints
Embedding models, vector databases and Spark workloads will be introduced
incrementally with resource checks. Existing unrelated containers and services
must remain untouched.

## B06 — Local embedding and vector indexing

The B06 indexing pipeline consumes accepted B05 records and immutable
Bronze originals. It creates token-aware chunks, preserves source and
section lineage, generates local CPU embeddings with Sentence Transformers,
and persists vectors and metadata using Qdrant local storage.

Model acquisition is explicit. Model caches and vector-store data remain
local and ignored by Git. Automated tests use deterministic mock embeddings
and do not require model downloads.

See `B06-CHUNKING-EMBEDDINGS-INDEXING.md` for the implementation contract.
