# B30.1 — Gate-to-Evidence Mapping

Date: 24 November 2026
Source: Existing Project B validation and inspection records
Purpose: Evidence reconciliation, not automatic acceptance.

## B07 — Retrieval and reranking

| Gate | Existing evidence | Assessment |
|---|---|---|
| B07.1 Semantic retrieval | Retrieval implementation and authorized retrieval test inventory | Evidence located; direct semantic retrieval gate needs confirmation |
| B07.2 Authorization before context assembly | Authorized retrieval ownership and scope tests | Strong evidence |
| B07.3 Configurable top-k | Retrieval implementation review | Direct gate-specific test evidence not established in supplied inventory |
| B07.4 Reranking and relevance thresholds | No specific test identified in supplied inventory | Evidence gap to resolve |
| B07.5 Relevant, irrelevant and adversarial cases | Grounding and adversarial-input tests | Partial; retrieval-specific relevance coverage needs confirmation |
| B07.6 Scores and selected source IDs | Retrieval trace/inspection evidence | Gate-specific retained result evidence needs confirmation |

## B08 — Grounded answers and citations

- B08.1-B08.2: grounded answer and valid citation tests.
- B08.3: empty retrieval, context-limit abstention and incomplete response tests.
- B08.4: conflicting sources can be cited together.
- B08.5: unknown chunk IDs and fabricated evidence quotes rejected; exact source quote accepted.
- B08.6: insufficient-evidence and abstention tests.

Evidence: validation-evidence/b01-b28-acceptance-review-20261122-134339.log

Assessment: Strong test evidence; retain the existing gate-level review requirement.

## B09 — Document-level authorization

- B09.1-B09.2: authorization roles, ownership, grants and document metadata tests.
- B09.3: authorized retrieval filters before grounded answer generation.
- B09.4: API authorization tests for restricted document and answer access.
- B09.5: cross-user and cross-role access denial tests.
- B09.6: privacy-safe audit trace and data-protection tests.

Evidence: test_authorization.py, test_authorized_retrieval.py,
test_api_authorization.py, test_grounding.py and test_data_protection.py.

Assessment: Strong test evidence.

## B10 — Agent orchestration and workflow state

- B10.1-B10.3: deterministic multi-step workflow, execution state and step tracking tests.
- B10.4: bounded retries, tool failure and interrupted workflow tests.
- B10.5: workflow state survives store recreation; interrupted work requires explicit replay.
- B10.6: deterministic multi-step workflow test.

Evidence: test_orchestration.py.

Assessment: Strong test evidence. Interrupted side-effecting work is not automatically replayed.

## B11 — Multi-step execution and permissions

- B11.1-B11.3: tool registry, role authorization and input/output schema tests.
- B11.4: iteration limits, tool-call budgets and execution deadlines.
- B11.5: unregistered tools rejected; no unrestricted shell execution capability is claimed.
- B11.6: unauthorized roles and malformed tool requests rejected.

Evidence: test_tool_registry.py and test_secure_orchestration.py.

Assessment: Strong test evidence, with the stated execution boundary.

## B12 — Human approval and intervention

- B12.1-B12.2: risk-based approval policy and approval lifecycle tests.
- B12.3: approval bound to exact action and arguments.
- B12.4: altered, expired and unauthorized approvals rejected.
- B12.5: requester/admin cancellation and intervention tests.
- B12.6: restricted handler cannot execute without approval.

Evidence: test_approvals.py, test_tool_registry.py,
test_secure_orchestration.py and test_api_authorization.py.

Assessment: Strong test evidence.

## B13 — Prompt-injection defence

- B13.1-B13.3: direct and indirect prompt-injection detection tests.
- B13.4: retrieved evidence is treated as untrusted; secure tool permissions are independently enforced.
- B13.5: direct and indirect injection test cases.
- B13.6: residual model-dependent limitations documented.

Evidence: test_grounding.py and PROMPT_INJECTION_LIMITATIONS.md.

Assessment: Strong test evidence with documented residual limitations.

## B14 — Data leakage and safe tool execution

- B14.1-B14.3: sensitive field classification, recursive redaction and credential masking tests.
- B14.4: tool input/output schema and sensitive-result rejection tests.
- B14.5: unauthorized disclosure and sensitive output rejection coverage.
- B14.6: fail-closed authorization, validation and security-critical execution tests.

Evidence: test_data_protection.py, test_tool_registry.py,
test_secure_orchestration.py and test_api_authorization.py.

Assessment: Strong test evidence; preserve documented boundaries.

## B15 — Audit and AI traceability

- B15.1: user/request authorization context and request correlation tests.
- B15.2: retrieval source and document-version provenance.
- B15.3: evaluation metadata and monitoring evidence.
- B15.4: tool calls, approval decisions and execution outcome audit tests.
- B15.5: sensitive audit metadata redaction tests.
- B15.6: ordered request trace and audit-chain verification tests.

Evidence: test_audit.py, test_api_authorization.py,
test_secure_orchestration.py, test_lineage_provenance.py and B29 demo evidence.

Assessment: Strong test evidence; B29 provides a deterministic local trace demonstration.

## B16 — RAG and agent evaluation

- B16.1: versioned dataset, manifest and digest validation tests.
- B16.2: retrieval ranking metric tests.
- B16.3: citation correctness and groundedness metric tests.
- B16.4: abstention metric and evaluator tests.
- B16.5: agent selection and completion metric tests.
- B16.6: security metric tests for unauthorized execution and approval bypass.
- B16.7: repeatable runs, configuration fingerprints and persisted result tests.

Evidence: tests/evaluation/test_dataset.py and
tests/evaluation/test_framework.py.

Assessment: Strong evaluation-framework test evidence. Do not infer live-model evaluation.

## B26 — Monitoring and recovery

- B26.1: API health, request outcome and latency monitoring integration.
- B26.2: batch ingestion outcome monitoring.
- B26.3: retrieval and grounding monitoring integration.
- B26.4: latency, throughput and evaluation metrics.
- B26.5: failed batch interruption and recovery tests; recovery is operator-directed.
- B26.6: persistent diagnostic export and retained failure evidence.

Evidence: test_monitoring.py, test_batch_ingestion.py,
OPERATIONAL_MONITORING_AND_RECOVERY.md and B26 inspection log.

Limitation: no automatic remediation or hosted monitoring dashboard is claimed.

## B27 — CI/CD and reproducible deployment

- B27.1: .github/workflows/ci.yml configures lint, formatting, tests and build.
- B27.2: dependency/security checks are configured; hosted execution is unverified.
- B27.3: wheel and source distribution build evidence exists.
- B27.4: CI_AND_REPRODUCIBLE_SETUP.md documents local setup.
- B27.5: prior clean-environment installation and API health evidence exists.
- B27.6: workflow is designed to run without paid inference services.

Limitations:
- GitHub-hosted CI execution has not been verified.
- A previous local pip-audit attempt failed because the environment ran out of disk space.
- Do not claim that this failed local audit passed.

## B28 — End-to-end lineage

- B28.1: source document to ingestion record provenance.
- B28.2: Bronze, Silver and Gold layer lineage and mappings.
- B28.3: chunk and embedding source-version provenance.
- B28.4: retrieval-to-answer source provenance.
- B28.5: tool action and approval trace linked to originating request.
- B28.6: audit and lineage reconstruction tests plus B29 deterministic demonstration.

Evidence: test_lineage_provenance.py, test_lakehouse.py,
test_audit.py, LINEAGE_AND_GOVERNANCE.md and B29 JSON/Markdown evidence.

Limitation: workflow execution is application-level; no HTTP workflow execution endpoint is claimed.

## B29 — Enterprise acceptance demonstration

Existing retained evidence:
- validation-evidence/b29-enterprise-acceptance-demo.json
- validation-evidence/b29-enterprise-acceptance-demo.md

Previously recorded result: 10/10 deterministic local scenarios passed;
26 focused demo and grounding tests passed.

Limitations: synthetic corpus, deterministic fake provider, no live model,
no production deployment and no HTTP workflow execution endpoint.

## B30.1 decision

B07.4 and B07.6 require explicit evidence confirmation.
Other B07 retrieval gates also require direct gate-to-test confirmation.

B08-B16: substantial existing test evidence mapped above.
B26-B28: implementation and validation evidence mapped with limitations.
B29: existing deterministic demonstration evidence retained.

B30.1 status: IN PROGRESS
B30.1 acceptance: NOT YET CLAIMED
No checklist gates are marked green by this report alone.
