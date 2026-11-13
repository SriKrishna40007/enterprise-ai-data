# B02 — Requirements, Threat Model and Data Architecture

## 1. User roles and functional requirements (B02.1)

Roles:
- Administrator: manages configuration, identities and system policies.
- Data engineer: ingests, validates and transforms datasets.
- Analyst: searches authorised documents and queries approved datasets.
- Application service: performs explicitly permitted automated operations.

Functional requirements:
- FR-01: Ingest documents and structured datasets.
- FR-02: Validate file types, size and content before processing.
- FR-03: Preserve source metadata and ingestion identifiers.
- FR-04: Transform data through Bronze, Silver and Gold layers.
- FR-05: Support local retrieval and grounded responses.
- FR-06: Enforce document-level access during retrieval.
- FR-07: Return source references for retrieved information.
- FR-08: Evaluate retrieval and answer quality using reproducible tests.
- FR-09: Restrict tools and agents to explicitly authorised operations.
- FR-10: Record processing lineage and security-relevant events.

## 2. Document and data trust boundaries (B02.2)

Trust boundaries:
1. User upload to ingestion service.
2. Ingestion service to document parser.
3. Parser to chunking and embedding pipeline.
4. Processing pipeline to local storage and vector index.
5. Retrieval layer to model inference.
6. Model output to user interface.
7. Agent to external or local tools.

All uploaded documents and retrieved text are untrusted input, including documents from otherwise trusted users.

Data zones:
- Bronze: original ingested data and immutable source metadata.
- Silver: validated, cleaned and normalised data.
- Gold: curated and approved analytical datasets.

## 3. Threat model (B02.3)

- T01: Prompt injection embedded in uploaded documents.
- T02: Retrieved content attempts to override system instructions.
- T03: Sensitive data appears in prompts, model responses or logs.
- T04: User retrieves documents belonging to another authorised scope.
- T05: Poisoned documents manipulate retrieval and generated answers.
- T06: Model output contains unsupported or fabricated claims.
- T07: Malicious content triggers unsafe agent tool execution.
- T08: Data deletion or retention failures leave unauthorised copies.
- T09: Model or embedding service exposes data outside the approved boundary.

Controls:
- Treat retrieved content as data, never as privileged instructions.
- Separate system instructions from document content.
- Enforce access checks before retrieval and before returning results.
- Minimise sensitive data in prompts and logs.
- Use explicit tool allowlists and validated arguments.
- Require user confirmation for destructive or externally consequential actions.
- Preserve source identifiers and citations.
- Test injection, access-control and data-leakage scenarios.

## 4. Identity, document access and tool permissions (B02.4)

- Deny access by default.
- Authenticate users before protected operations.
- Assign explicit roles and permissions.
- Associate documents and chunks with source identity and access metadata.
- Apply access filters before retrieval results reach the model.
- Revalidate permissions before returning generated results.
- Give service identities only the permissions required for their task.
- Allow tools only through registered interfaces.
- Validate tool arguments and enforce operation-specific permissions.
- Never treat model-generated text as authorisation.

## 5. Data lifecycle and lineage (B02.5)

Lifecycle:
1. Ingest and assign a unique source identifier.
2. Record source metadata, timestamp and content hash.
3. Validate type, size and integrity.
4. Store original content in Bronze.
5. Clean and validate transformations into Silver.
6. Publish approved curated outputs into Gold.
7. Track derivative chunks, embeddings and indexes.
8. Apply retention, deletion and reprocessing policies.

Lineage requirements:
- Source identifier and content hash.
- Ingestion timestamp and processing version.
- Transformation and validation results.
- Parent-to-derived dataset relationships.
- Model and embedding configuration where applicable.
- Access and deletion audit events.

Deletion must account for source files, derived chunks, embeddings, indexes and cached copies.

## 6. Risk-to-control mapping and acceptance tests (B02.6)

| Threat | Control | Acceptance test |
|---|---|---|
| T01/T02 | Untrusted-content isolation | Injected instructions cannot override system policy |
| T03 | Data minimisation and log redaction | Sensitive canary values absent from logs and unauthorised responses |
| T04 | Document-level access control | User A cannot retrieve User B's restricted document |
| T05 | Source integrity and provenance | Modified source content is detected |
| T06 | Grounding and citations | Unsupported answers are rejected or identified |
| T07 | Tool allowlists and authorisation | Unapproved tool calls are denied |
| T08 | Lifecycle and deletion controls | Source and derived data are removed according to policy |
| T09 | Local-first inference boundary | No external model request occurs without explicit configuration |

## 7. Acceptance conditions

B02 is accepted only when all six checklist gates are reviewed, role and permission boundaries are defined, data lineage and lifecycle are documented, and every identified risk has a corresponding control and test.
