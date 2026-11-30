# System Architecture

## Overview
Enterprise AI & Data is a local-first platform for governed ingestion, authorized retrieval, grounded answers, controlled tool execution, auditability, evaluation, and lakehouse processing.

## Components
- **API:** FastAPI health, readiness, metrics, sessions, model generation, ingestion, answers, approvals, audit, and administration.
- **Ingestion:** Source validation, batch ingestion, quality checks, and transformations.
- **Authorization:** Server-side principal and document-scope checks; access must fail closed.
- **Retrieval and grounding:** Authorized evidence retrieval, provenance, and grounded answer construction.
- **Model integration:** Configurable provider abstraction and local model operation.
- **Secure orchestration:** Registered tools, action-bound approvals, and execution-time authorization.
- **Audit and monitoring:** Correlated events, hash-chain verification, metrics, and diagnostics.
- **Lakehouse:** Bronze, Silver, and Gold layers with run metadata and manifests.
- **Evaluation:** Deterministic datasets and repeatable evaluation runs.

## Main data flows

### Ingestion
Sources enter through ingestion services or API routes. They are validated, transformed, and made available to configured retrieval and lakehouse processing.

### Question answering
The requesting principal is resolved server-side. Authorization scopes constrain retrieval. Evidence is used to construct a grounded answer with provenance, with model generation handled through the configured provider.

### Controlled actions
Actions are selected from registered tools. Sensitive execution requires an applicable approval, and authorization is checked again at execution time.

### Audit
Operations emit correlated audit events. Hash-chain verification supports tamper detection; it does not guarantee tamper-proof storage or durability.

### Lakehouse
Processing uses Bronze, Silver, and Gold layers. Run metadata and manifests identify produced outputs, and a current-run pointer identifies the selected output set.

## API boundaries
Query validation validates requests; it does not itself perform retrieval or model generation. Secure workflow execution is provided by the application-level workflow engine. This release candidate does not expose a general HTTP workflow execution endpoint.

## Security limitations
- Prompt-injection detection can produce false positives and false negatives.
- Redaction is not comprehensive data-loss prevention.
- Complete deletion across original data, derivatives, caches, and backups has not been demonstrated.
- Application-level network egress allowlisting has not been demonstrated.
- Local-only model operation depends on deployment configuration and network controls.

These limitations are documented risks, not claims of production certification or complete isolation.

## Operations
See `docs/CI_AND_REPRODUCIBLE_SETUP.md` for environment setup and reproducible builds, and `docs/OPERATIONAL_MONITORING_AND_RECOVERY.md` for operational procedures.

## Release status
This describes the current release candidate. It does not assert that hosted CI acceptance or the final v1.0.0 programme release has occurred.
