# B06 — Chunking, Embeddings and Indexing

Status: Implementation and validation complete — Git checkpoint pending
Scope: B06.1 through B06.6
Execution: Local-first, CPU-first

## 1. Objective

Extend the accepted B05 document-ingestion capability into a local
chunking, embedding and vector-indexing pipeline.

B06 consumes accepted B05 records and their original Bronze content.
It must not mutate or replace Bronze source files.

## 2. Technology decisions

| Concern | Selection |
|---|---|
| Embedding library | sentence-transformers |
| Embedding model | sentence-transformers/all-MiniLM-L6-v2 |
| Model execution | CPU |
| Embedding dimensions | 384 |
| Vector database | Qdrant Client local persistent mode |
| Vector persistence | Local project data directory |
| Automated test embeddings | Deterministic mocks |

No hosted embedding API or paid cloud AI service is required.

## 3. Initial chunking configuration

The initial configurable defaults are:

- Target chunk size: 220 tokens
- Chunk overlap: 40 tokens
- Minimum chunk size: 20 tokens
- Embedding batch size: 32

These are initial engineering defaults. They must be validated through
boundary, overlap, short-document and long-document tests.

Token boundaries must use the selected model's tokenizer so that chunk
sizes remain compatible with the model's input limit.

## 4. Metadata and lineage

Every chunk must preserve sufficient information to trace it to its
original B05 document.

Required metadata:

- source_id
- record_id
- source content SHA-256
- original filename
- chunk_id
- chunk_index
- chunk start and end positions
- chunk text or its supported payload representation
- section heading when available
- parser and chunking contract versions

Markdown section headings should be preserved where available.
Do not fabricate page numbers for TXT or Markdown documents.

Chunk identifiers must be deterministic for a given source version
and chunk position.

## 5. Embedding behavior

The embedding adapter must:

- Load the selected model locally.
- Use CPU execution by default.
- Produce 384-dimensional vectors.
- Validate vector dimensions and finite numeric values.
- Support bounded batches.
- Avoid downloading models during API startup or automated tests.
- Fail clearly when the required local model is unavailable.

Model acquisition is an explicit setup operation.

## 6. Qdrant behavior

Use Qdrant local persistent storage. Do not require a separate Qdrant
server for the initial B06 implementation.

The indexing layer must support:

- Collection creation with the expected vector dimensions.
- Upsert of chunk vectors and metadata.
- Idempotent re-indexing.
- Replacement or removal of stale chunks after source changes.
- Deletion of all indexed chunks belonging to a source.
- Retrieval-readiness validation.

Persistent vector data is local generated data and must not be committed.

## 7. Proposed module boundaries

- chunking.py: token-aware chunking and section metadata.
- embeddings.py: model adapter and vector validation.
- vector_store.py: Qdrant collection and point operations.
- indexing.py: orchestration of B05 records, chunks and vectors.

The existing ingestion.py remains the B05 ingestion boundary and must
not be rewritten as part of B06.

## 8. Privacy and storage boundaries

- Bronze originals remain immutable.
- Model files remain in an ignored local cache.
- Qdrant persistence remains in an ignored local data directory.
- No document content is sent to hosted embedding services.
- No model download occurs implicitly during normal application startup.
- Tests use deterministic fake embeddings and temporary vector storage.

## 9. Installation

Activate the project virtual environment in Git Bash.

Install the pinned dependencies using the official PyTorch CPU wheel index:

    python -m pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock.txt

Install the local project package:

    python -m pip install -e .

Validate the environment:

    python -m pip check

The lock file records the exact tested environment versions. When
dependencies change, regenerate and review the lock file deliberately.

## 10. Acceptance gates

- B06.1 Configurable chunking and overlap.
- B06.2 Source and section metadata preservation.
- B06.3 Local Sentence Transformers embeddings.
- B06.4 Qdrant vector and metadata persistence.
- B06.5 Index updates and deletion.
- B06.6 Chunk boundary, metadata and retrieval-readiness tests.

B06 is not accepted until all six gates, integration, regression tests,
documentation, cleanup and Git checkpoint are complete.


## 11. Implementation and validation evidence

### Implemented capabilities

| Acceptance gate | Implementation evidence |
|---|---|
| B06.1 Configurable chunking and overlap | Tokenizer-aware chunking, configurable target size, overlap, minimum size and deterministic chunk identifiers. |
| B06.2 Source and section metadata | Source lineage, content hash, record identity, filename, chunk positions, parser/chunking versions and Markdown section headings. |
| B06.3 Local embeddings | Offline-capable Sentence Transformers adapter, CPU execution, 384-dimensional output validation and bounded batches. |
| B06.4 Qdrant persistence | Local persistent Qdrant collection, vector and metadata upsert, search and persistence validation. |
| B06.5 Index updates and deletion | Idempotent indexing, source replacement, stale point removal and source deletion. |
| B06.6 Boundary and readiness tests | Automated coverage for chunk boundaries, metadata, Bronze path confinement, indexing behavior and Qdrant readiness. |

### Automated validation

- Full test suite: **158 passed**.
- Indexing tests: **14 passed**.
- Ruff lint: passed.
- Ruff format check: passed; 25 files already formatted.
- Dependency consistency: `python -m pip check` passed with no broken requirements.
- `git diff --check`: passed; only line-ending notices were reported for README.md and docs/ARCHITECTURE.md.

### Local integration evidence

A real-model smoke test was completed using the locally cached
`sentence-transformers/all-MiniLM-L6-v2` model in offline CPU mode.

- Model output: 384 dimensions.
- B05-to-B06 integration: accepted a temporary Markdown document and indexed one chunk.
- Qdrant: persisted one point and returned one semantic retrieval result.
- Bronze immutability: the original document SHA-256 remained unchanged.
- Test data was isolated in temporary directories.

### Storage and privacy checks

- Local model cache is ignored by Git.
- Local vector storage is ignored by Git.
- Generated Bronze content is ignored by Git; only the `.gitkeep` placeholder is tracked.
- No hosted embedding service or paid cloud AI service was used.
- The existing B05 `ingestion.py` was preserved.

### Checkpoint status

Implementation and validation evidence is complete. Formal B06 acceptance
remains pending the final repository review and authorized Git checkpoint.
Do not mark B06 GREEN before that checkpoint is complete.
