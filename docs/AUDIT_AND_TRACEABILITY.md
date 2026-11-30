# Audit and Traceability

## Purpose

The audit subsystem records privacy-conscious events that allow an operator to
reconstruct the lifecycle of a request and correlate identity, authorization,
retrieval, answer, and approval activity.

## Storage and event model

Events are stored in the local SQLite database `audit.sqlite3`. Each event
contains a unique event ID and request ID, UTC timestamp, event type, optional
principal ID and authorization decision, redacted structured metadata, the
previous-event hash, and the current event hash.

The request ID is returned in the `X-Request-ID` response header. Events for a
request can be retrieved in append order to reconstruct its recorded lifecycle.

## Recorded event families

- Request lifecycle: `request.started`, `request.completed`.
- Model operation: `model.response.completed` (model/provider/completion
  metadata only).
- Identity and document operations: principal provisioning, ingestion
  authorization, and ingestion completion.
- Answer pipeline: answer authorization, retrieval completion, and answer
  completion, including selected source/chunk identifiers and citation
  identifiers where available.
- Human approval: approval requested, read, decided, and cancelled.
- Workflow tool execution: `tool.execution.started`,
  `tool.execution.completed`, and `tool.execution.failed`, including the
  authenticated principal, workflow/step identifiers, tool name, action digest,
  and failure type where applicable.

Audit metadata is intended to contain identifiers, statuses, decisions,
versions, counts, and digests—not underlying business content.

## Workflow integration boundary

`SecureWorkflowEngine` accepts an audit callback. The
`workflow_audit_callback()` adapter binds those events to an `AuditService`
request ID and persists them in the same SQLite audit stream. Integration tests
exercise successful and failed tool execution and verify request-scoped
reconstruction, redaction boundaries, and hash-chain integrity.

The current HTTP API does not expose or instantiate a workflow execution route.
The engine-to-audit persistence integration is therefore available to application
callers but is not yet an end-to-end HTTP workflow integration.

## Privacy boundaries

Do not add raw prompts, user queries, document bytes, model answer text,
credentials, API tokens, or approval argument payloads to audit metadata.
Sensitive metadata is passed through the data-protection redaction function
before persistence. Route-level tests verify that a submitted confidential
answer query is not present in the SQLite audit database.

Redaction is a defense-in-depth control, not permission to submit secrets to
the audit API. Callers must continue to provide only explicitly approved
metadata fields.

## Integrity properties and limitations

Events are serialized as canonical JSON and linked using SHA-256 hashes. The
`verify_chain()` operation checks each event hash and its link to the preceding
event. This makes accidental or partial tampering detectable.

This is **tamper-evident, not tamper-proof**. An administrator or attacker with
sufficient write access to the local SQLite database could rewrite the complete
database and recompute the chain. The current implementation is not a remote
write-once store, signed external checkpoint service, or independently
protected log archive.

## Operational considerations

- Restrict filesystem permissions on the data directory and audit database.
- Back up the audit database together with the application's protected data.
- Run `AuditService.verify_chain()` as part of integrity checks and recovery
  validation.
- Treat audit database access as privileged because event metadata can still
  contain operational identifiers and workflow details.
- Audit persistence failures are logged with request correlation and exception
  type; the current middleware does not guarantee durable audit delivery when
  the local database is unavailable.
