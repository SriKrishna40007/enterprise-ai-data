# B15 — Audit Logging and AI Traceability Acceptance

Date: 25 November 2026
Status: Accepted

## Acceptance evidence

1. Request and authorization context:
   Request-correlated audit events record request lifecycle and authorization
   decisions. API tests cover successful requests and authorization denials.

2. Retrieval sources and document versions:
   Retrieval and answer traceability preserve source, record, chunk, checksum,
   and version/provenance identifiers. See docs/LINEAGE_AND_GOVERNANCE.md.

3. Model/provider and evaluation metadata:
   The model API records model.response.completed with model, provider, and
   completion status. Evaluation runs persist privacy-safe run metadata.
   The API regression test verifies the model audit event, metadata,
   prompt exclusion from the audit database, and hash-chain integrity.

4. Tool calls, approvals and execution outcomes:
   Workflow audit callbacks persist execution events. Approval and workflow
   tests verify traceability of decisions and outcomes.

5. Sensitive-data protection:
   Audit metadata is redacted. Raw prompts, queries, documents, answers,
   credentials, and approval arguments are excluded from audit records.

6. Request-to-answer trace reconstruction:
   Request IDs correlate lifecycle events. AuditService supports ordered
   request-scoped event retrieval and hash-chain verification.

## Validation

- Project-wide validation on 25 November 2026:
  608 tests passed; Ruff lint and format checks passed; pip check passed.
- Focused API validation after adding the model audit regression:
  19 tests passed in 2.82 seconds.
- Ruff format check passed.
- Ruff lint passed.
- git diff --check passed.

## Scope and limitations

The SHA-256 audit chain is tamper-evident, not tamper-proof.
Workflow execution audit integration is application-level; it does not
claim a dedicated HTTP workflow execution endpoint.
Model audit metadata excludes response content and raw prompts.

No release commit or tag is created by this acceptance update.
