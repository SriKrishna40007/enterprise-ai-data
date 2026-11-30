# B26 — Monitoring, Observability and Recovery Acceptance

Date: 25 November 2026
Status: Accepted

## Acceptance evidence

- API health and readiness endpoints implemented.
- Authenticated operational metrics and diagnostics endpoints.
- API request correlation, latency and failure monitoring.
- Ingestion batch outcome monitoring.
- Retrieval and answer operation monitoring.
- Evaluation quality metric monitoring.
- SQLite operational event persistence.
- Privacy-filtered diagnostic export.
- Operator-directed ingestion and component recovery procedures.

## Recovery evidence

Automated tests demonstrate:
- Interrupted indexing resumes from persisted payload.
- Crash-window recovery preserves the same record.
- Failed batch items are isolated and recoverable.
- Schema-version mismatches prevent unsafe resume.
- Monitoring records batch interruption and recovery outcomes.

## Validation

- Targeted validation: 68 passed in 12.93 seconds.
- Ruff lint: passed.
- Ruff format: passed; 5 files already formatted.
- git diff --check: passed.

## Limitations

- No hosted dashboard or external alert delivery.
- No automatic remediation.
- Diagnostic export is a local operation.
- Monitoring is best-effort and does not guarantee application recovery.
