# Metadata, Lineage and Governance

## Metadata ownership

SQLite `document_ingestions` is the authoritative metadata store for ingested
documents. It retains source and record identifiers, filename, media types,
byte size, SHA-256 checksum, UTC ingestion time, parser and contract versions,
status and immutable Bronze storage path.

Original Bronze bytes remain the provenance authority. A checksum or size
mismatch prevents promotion.

## Bronze-to-Silver lineage

Lakehouse contract 1.2 writes record-level lineage into each new immutable run
manifest. Every eligible Bronze record has one outcome:

- `promoted`: a Silver record with the same record and source identity, including
  Bronze checksum, normalized checksum, parser, contract and transformation versions.
- `deduplicated`: excluded by source-scoped normalized-content deduplication.
  The manifest records the outcome and reason without inventing a Silver ID.

The manifest reconciles promoted and deduplicated records against Silver and
duplicate counts.

## Silver-to-Gold lineage

Each Gold aggregate group records its ingestion date, source ID and complete
list of contributing Silver record IDs. Validation ensures every Silver record
belongs to exactly one Gold group, with matching date and source.

## Retrieval and answer provenance

Retrieved chunks retain source ID, record ID, chunk ID, content checksum,
parser version, contract version and chunking version. Grounded citations,
API responses and `answer.completed` audit events preserve those same fields.

## Governance and access boundaries

The local authorization service remains authoritative for principals, roles,
document ownership and explicit read grants. Authorized retrieval derives
permitted source IDs server-side before querying the retrieval store. Caller
filters can narrow permitted scope but cannot expand it. Revocation, inactive
principals and invalid credentials remain fail-closed.

## Audit and privacy

Audit events retain trace and provenance metadata without document text,
credentials or secrets. The append-only hash chain is tamper-evident, not
tamper-proof; it does not replace host, database or filesystem security.

## Reconstruction procedure

1. Identify the run through the published `current.json` pointer.
2. Validate the run manifest and lakehouse contract version.
3. Locate the Bronze record by source and record ID.
4. Verify its checksum and parser/contract versions.
5. Follow its Bronze-to-Silver outcome and normalized checksum.
6. Find the Silver record in the Gold group's contributing record IDs.
7. Use answer citation provenance to identify the indexed source version and chunk.
8. Correlate the request ID with audit events to reconstruct retrieval and answer
   provenance.

Contract 1.2 changes the run identity. Existing 1.1 runs remain immutable
historical artifacts; a subsequent pipeline run creates a new 1.2 manifest
rather than rewriting an older run.

## Approval-to-execution audit correlation

Restricted tool actions are traceable across the approval API and secure
workflow execution without persisting raw action arguments or tool results
in the audit log.

The lifecycle is recorded as follows:

1. `approval.requested` records the approval ID, workflow ID, step ID, tool
   name, action digest and initial status under the API request ID.
2. `approval.decided` records the same approval and action identifiers,
   decision status and deciding principal under the administrator's API
   request ID.
3. After `ApprovalService.consume()` atomically validates and consumes the
   exact approved action, `approval.consumed` records the approval ID,
   workflow ID, step ID, tool name and the approval service's authoritative
   action digest.
4. `tool.execution.started`, `tool.execution.completed` or
   `tool.execution.failed` records the execution outcome. For an
   approval-protected action, these events carry the same approval ID and
   action digest as the consumption event.

These events can have different request IDs because approval creation,
decision and workflow execution are separate requests. Reconstruct the
lifecycle by matching `approval_id`, `workflow_id`, `step_id` and
`action_digest` across the request-specific event lists. The approval
service's action digest binds the workflow, step, tool, exact arguments and
requester identity; raw arguments are not copied into audit metadata.

Use `AuditService.verify_chain()` to verify the integrity of the complete
local append-only audit hash chain. This is tamper-evident verification,
not a claim that a local database is tamper-proof.
