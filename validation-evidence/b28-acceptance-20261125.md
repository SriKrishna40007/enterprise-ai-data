# B28 — End-to-end lineage acceptance

Date: 25 November 2026
Project: Enterprise AI & Data
Status: Accepted — all six detailed gates supported

## Acceptance mapping

| Gate | Evidence and outcome |
|---|---|
| B28.1 — Source document to ingestion record | `document_ingestions` is the authoritative metadata store. Original Bronze bytes, source/record identifiers, checksum, parser and contract versions are retained. Checksum mismatch blocks promotion. |
| B28.2 — Bronze, Silver and Gold | Immutable lakehouse manifests record promoted and deduplicated Bronze outcomes. Silver-to-Gold mappings record contributing Silver record IDs and are validated. End-to-end promotion and lineage reconstruction tests passed. |
| B28.3 — Chunks and embeddings to source version | Indexing creates chunks with source ID, record ID, content checksum, parser version, contract version and chunking version. Vector-store upsert persists the chunk dataclass as point payload; retrieval reads the provenance fields back. |
| B28.4 — Retrieval to generated answer | Retrieved chunks and grounded citations preserve source-version metadata. Answer-context tests verify these fields. B29 demonstration evidence verifies source-to-citation chunk correlation. |
| B28.5 — Tool actions and approvals to originating request | Approval API audit events record approval ID, workflow ID, step ID and action digest. Secure workflow execution carries approval ID and the authoritative digest into consumption and tool-execution events. The B29 demonstration records approved-action correlation and verifies its audit trace. |
| B28.6 — Complete auditable lineage | `LINEAGE_AND_GOVERNANCE.md` documents reconstruction from the current run pointer through Bronze, Silver, Gold, chunks, citations and audit events. Audit hash-chain verification is implemented and the B29 demonstration records successful verification. |

## Validation evidence

- Focused B28 regression: **142 passed** in 138.68 seconds.
- Lakehouse-specific retest: **11 passed** in 129.85 seconds.
- `ruff check .`: passed.
- `ruff format --check .`: 79 files already formatted.
- `git diff --check`: passed.
- Full focused validation log: `b28-final-validation-20261125.log`.
- Earlier focused validation log: `b28-focused-validation-20261125.log`.
- Lakehouse retest log: `b28-lakehouse-retest-20261125.log`.

The Py4J closed-stream logging message occurred during interpreter shutdown after the successful test run. It did not change the pytest exit status. Git line-ending warnings were non-fatal; `git diff --check` returned exit code 0.

## Acceptance boundaries

- The Windows Hadoop native binaries remain outside the repository. `HADOOP_HOME` and `PATH` were configured for the validation shell only.
- Approval creation, decision and workflow execution may use different request IDs; correlation uses approval ID, workflow ID, step ID and action digest.
- The audit hash chain is tamper-evident, not tamper-proof.
- Hosted CI, production deployment and independent UAT are not claimed by this B28 acceptance.
- No milestone commit or push was created. The consolidated Git release remains deferred under the programme's release policy.

## Progress after acceptance

- Programme Governance: 10/10 — 100.00%.
- Project A: 7/30 — 23.33%.
- Project B: 28/30 — 93.33%.
- Programme Completion: 0/3 — 0.00%.
- Combined Programme: 45/73 — 61.64%.

B27.2 remains open pending hosted CI validation. B30 remains deferred until final programme release.
