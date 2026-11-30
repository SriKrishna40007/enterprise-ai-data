# B30.3 — Project B Data and AI Security Review

Date: 29 November 2026
Review status: Accepted — residual risks explicitly approved on 29 November 2026

## 1. Identity and authorization

Evidence:
- Server-derived document authorization scopes.
- Fail-closed behavior for inactive principals, invalid credentials and empty scopes.
- Unauthorized sources excluded before grounded answer generation.
- Approval ownership, administrator-only decisions and requester restrictions.
- Execution-time permission rechecks.

Relevant tests:
- tests/test_authorization.py
- tests/test_authorized_retrieval.py
- tests/test_api_authorization.py
- tests/test_approvals.py
- tests/test_secure_orchestration.py
- tests/test_vector_store.py

Assessment: Controls are implemented and have automated regression coverage.

## 2. AI and tool execution security

Evidence:
- Retrieved content is treated as untrusted data.
- System policy is separated from user and retrieved content.
- Deterministic prompt-injection detection covers a bounded set of patterns.
- Tool execution uses registered interfaces, authorization checks and action-bound approval.
- Approval is consumed atomically for the exact approved action.

Relevant tests:
- tests/test_grounding.py
- tests/test_secure_orchestration.py
- tests/test_tool_registry.py
- tests/test_approvals.py

Limitations:
- Pattern detection can produce false positives and false negatives.
- Novel, obfuscated, multilingual, encoded and indirect attacks may evade detection.
- Model behavior is not guaranteed to resist every injection attempt.
- No end-to-end HTTP workflow execution route is claimed.

## 3. Sensitive-data protection

Evidence:
- Recursive structured-data redaction.
- Credential and email-pattern redaction.
- Sensitive metadata exclusion from audit events.
- API error and log redaction tests.
- Raw prompt/query exclusion from audit persistence tests.

Relevant tests:
- tests/test_data_protection.py
- tests/test_api.py
- tests/test_audit.py
- tests/test_api_authorization.py

Limitation:
The implemented patterns are defense in depth, not comprehensive data-loss prevention. Callers must continue to avoid submitting unapproved sensitive content.

## 4. Audit integrity and traceability

Evidence:
- Request-correlated lifecycle and authorization events.
- Retrieval, answer, model and approval provenance.
- SHA-256 linked event chain and tamper detection.
- Privacy-safe workflow audit integration.

Relevant tests:
- tests/test_audit.py
- tests/test_admin_observability.py
- tests/test_api.py
- tests/test_secure_orchestration.py

Limitations:
- The local chain is tamper-evident, not tamper-proof.
- A privileged actor can rewrite the SQLite database and recompute the chain.
- Durable audit delivery is not guaranteed when the local database is unavailable.
- No independent remote write-once archive is established.

## 5. Data lifecycle and deletion

Evidence:
- Source-specific indexed chunk deletion exists through IndexingService and VectorStore.
- Batch ingestion contains a source-index cleanup operation.
- Authorization metadata uses foreign-key cascade relationships.
- Lineage documentation preserves source, record, checksum and derivative provenance.

Residual risk:
The reviewed evidence does not establish complete deletion of original Bronze files, all lakehouse derivatives, embeddings, vector indexes, caches and backups under one verified retention/deletion operation.

Disposition:
Do not claim end-to-end retention or deletion guarantees. A complete lifecycle deletion control and verification remain a follow-up requirement.

## 6. Model and embedding network boundary

Evidence:
- Default model provider is local Ollama.
- Default Ollama endpoint is http://127.0.0.1:11434.
- Embedding initialization requires an existing local model directory.
- Embedding initialization sets Hugging Face and Transformers offline environment flags.
- CI configures offline model environment variables.

Residual risk:
OLLAMA_BASE_URL is configurable. The reviewed evidence does not establish an application-level network egress allowlist or prevent an operator from configuring a remote inference endpoint.

Disposition:
Local inference is the default, not an enforced network isolation guarantee. Remote inference must require explicit trusted configuration and an approved data boundary.

## 7. Overall review conclusion

The project demonstrates meaningful local controls for authorization, tool execution, approval enforcement, prompt-injection defense in depth, sensitive-data redaction, provenance and audit integrity.

The following limitations remain explicit:
1. Complete end-to-end data deletion and retention are not demonstrated.
2. Network egress is not enforced by an application-level allowlist.
3. Prompt-injection detection is bounded and cannot guarantee safety.
4. Local audit storage is not tamper-proof or guaranteed durable during storage failure.
5. Comprehensive DLP and production-grade security certification are not claimed.

This review does not claim production certification, complete isolation, or elimination of all AI security risks.

No commit, push, tag or release was created.

## 8. Residual risk acceptance

Approved by the project owner on 29 November 2026 for the current local
release candidate:

1. Complete end-to-end data deletion and retention are not yet demonstrated.
2. Network egress is not enforced by an application-level allowlist.

Both risks are accepted with the following conditions:
- They remain explicitly documented and must not be represented as solved.
- Complete lifecycle deletion verification remains a future-hardening requirement.
- Network egress enforcement remains a future-hardening requirement.
- Remote inference must use explicit trusted configuration and an approved data boundary.

This approval does not waive the other limitations documented in this review
or claim production certification.
