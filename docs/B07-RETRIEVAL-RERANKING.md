# B07 — Retrieval, Reranking and Relevance Optimisation

Status: Formally accepted — 25 November 2026. Interim Git checkpoints are deferred; consolidated programme release remains pending.
Scope: B07.1 through B07.6
Execution: Local-first, CPU-first

## 1. Objective

Implement a local retrieval service that searches indexed B06 document chunks,
restricts candidate retrieval to an explicitly supplied trusted source scope,
reranks candidates for relevance, applies a configurable relevance threshold,
and returns selected context with source and chunk provenance.

B07 builds on the accepted B06 chunking, embedding and Qdrant indexing
capabilities. It does not replace the B05 ingestion contract or B06 indexing
pipeline.

## 2. Technology decisions

| Concern | Selection |
|---|---|
| Vector retrieval | Existing local Qdrant persistent store |
| Query embeddings | Existing local embedding service |
| Candidate retrieval | Configurable semantic top-k |
| Reranking | Deterministic lexical and semantic weighted score |
| Relevance filtering | Configurable minimum relevance score |
| Authorization filter | Qdrant source-ID allowlist applied before candidate return |
| Automated tests | Deterministic fake embeddings and temporary Qdrant stores |

No hosted retrieval, reranking API or paid AI service is required.

## 3. Retrieval configuration

`RetrievalConfig` provides:

- `candidate_top_k`: maximum semantic candidates fetched from Qdrant.
- `top_k`: maximum final ranked results returned.
- `min_relevance_score`: minimum accepted combined relevance score.
- `semantic_weight`: contribution of the semantic similarity score.
- `lexical_weight`: contribution of query-term overlap.

The default configuration is:

| Setting | Default |
|---|---:|
| Candidate top-k | 20 |
| Final top-k | 5 |
| Minimum relevance score | 0.25 |
| Semantic weight | 0.65 |
| Lexical weight | 0.35 |

Configuration validation rejects non-positive top-k values, a final top-k
larger than candidate top-k, thresholds outside the range 0 to 1, negative
weights, non-finite thresholds or weights, and a configuration with no
positive reranking weight.

## 4. Retrieval and reranking behavior

The retrieval pipeline:

1. Validates the query and supplied source scope.
2. Returns no context when the authorization scope is empty.
3. Generates a local query embedding.
4. Requests semantic candidates from Qdrant with the source allowlist filter.
5. Calculates lexical overlap between distinct query terms and candidate text.
6. Combines semantic and lexical scores using the configured weights.
7. Rejects candidates below the minimum relevance threshold.
8. Sorts accepted candidates deterministically and returns at most final top-k.

The combined relevance score is the weighted average:

`(semantic_weight * semantic_score + lexical_weight * lexical_score) / (semantic_weight + lexical_weight)`

Semantic scores are bounded to the range 0 to 1 before combination.
Lexical scores represent the fraction of distinct query terms present in a
candidate chunk.

This is a deterministic lexical reranker. It is not a cross-encoder or
learned neural reranker.

## 5. Source filtering and security boundary

The vector-store search accepts an optional `allowed_source_ids` sequence.
When supplied, Qdrant applies a `MatchAny` condition on the indexed
`source_id` payload before returning candidate points.

If a separate `source_id` filter is also supplied, both conditions are
combined using Qdrant `must` conditions.

An empty allowlist returns no candidates. Malformed source identifiers are
rejected. The retrieval service also rejects an empty or malformed scope.

### Important trust boundary

`allowed_source_ids` is a trusted internal authorization scope. It must be
calculated by a trusted authorization component, not accepted directly from
an untrusted API request or caller-controlled document list.

The current API bearer-token authentication does not establish user identity,
roles, document ownership or document-level permissions. B07 therefore
provides source-scope enforcement inside the retrieval primitive; it does
not claim to implement the complete user/role authorization system.

B09 must define and enforce the identity, role, ownership and document access
policy that supplies this trusted scope. Retrieval must not be exposed through
an API that lets a caller choose their own permitted source identifiers.

## 6. Result provenance and trace

Each returned `RetrievedChunk` includes:

- source ID
- record ID
- chunk ID and chunk index
- chunk text and optional section heading
- semantic score
- lexical score
- combined relevance score

`RetrievalTrace` records:

- number of candidates considered
- selected source identifiers
- selected chunk identifiers

The trace and result metadata provide the basis for later citation and
retrieval observability work. They do not by themselves establish an
end-to-end audit log or prove user authorization.

## 7. Proposed module boundaries

- `retrieval.py`: retrieval configuration, candidate selection, local
  reranking, relevance filtering and trace construction.
- `vector_store.py`: Qdrant search and source-scope filtering.
- `embeddings.py`: existing local query embedding adapter.
- `indexing.py`: existing B06 indexing orchestration.

The existing B05 ingestion and B06 indexing boundaries remain intact.

## 8. Adversarial content handling

Retrieved document text is treated as data by the retrieval service. A test
confirms that instruction-like text inside a document is returned as document
content rather than executed by the retrieval code.

This is not a complete prompt-injection defence. Safe prompt construction,
model-context isolation, tool permissions and output validation remain
separate application and model-integration responsibilities.

## 9. Usage

The retrieval service is intended to be called by a trusted internal
component that has already resolved the permitted source scope.

Example:

```python
from enterprise_ai_data.retrieval import RetrievalConfig, RetrievalService

retrieval = RetrievalService(
    embeddings,
    vector_store,
    RetrievalConfig(
        candidate_top_k=20,
        top_k=5,
        min_relevance_score=0.25,
    ),
)

response = retrieval.retrieve(
    "company policy document retention",
    allowed_source_ids=trusted_authorization_scope,
)

for result in response.results:
    print(
        result.source_id,
        result.chunk_id,
        result.semantic_score,
        result.lexical_score,
        result.relevance_score,
    )
```

## 10. Acceptance gates

| Gate | Requirement | Evidence |
|---|---|---|
| B07.1 | Semantic retrieval | Local embeddings and Qdrant candidate search. |
| B07.2 | Authorization filtering | Qdrant source allowlist applied before candidates are returned; empty scope fails closed. Full ACL integration remains B09. |
| B07.3 | Configurable top-k | Separate candidate and final top-k settings. |
| B07.4 | Reranking and thresholds | Weighted semantic/lexical scoring, deterministic ordering and relevance threshold. |
| B07.5 | Relevant, irrelevant and adversarial tests | Tests cover relevance, weak matches, unauthorized sources and instruction-like document text. |
| B07.6 | Retrieval scores and source identifiers | Results include three relevance scores; trace includes selected source and chunk IDs. |

## 11. Automated validation evidence

- Full Project B test suite: **197 passed**.
- Retrieval-specific tests: **32 passed**.
- Indexing regression tests: **15 passed**.
- Ruff lint: passed.
- Ruff format check: passed; 27 files formatted.
- Dependency consistency: `python -m pip check` passed.
- Python compilation: passed.
- Regression hardening covers non-finite or malformed semantic scores and invalid payload metadata.
- `git diff --check`: passed.

The indexing-to-retrieval integration test verifies retrieval of an indexed
document within the supplied source scope and validates selected chunk IDs.

## 12. Limitations and dependencies

- The lexical reranker is a deterministic baseline, not a learned cross-encoder.
- Source allowlisting is not equivalent to user authentication or a complete document ACL system.
- The current API does not resolve user roles or document permissions.
- B09 must provide the trusted authorization scope before secure API retrieval can be claimed.
- B08 context assembly must preserve the authorization boundary and treat retrieved text as untrusted input.
- No remote or paid AI service is required.

## 13. Checkpoint status

Implementation, automated validation and documentation are complete.
Formal B07 acceptance remains pending the final Git checkpoint and
synchronization with the Master Control repository.

No remote push or release is claimed.
