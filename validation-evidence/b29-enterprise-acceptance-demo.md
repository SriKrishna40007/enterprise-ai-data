# B29 Enterprise Acceptance Demonstration

**Result:** PASS

**Execution:** deterministic local application-level demonstration.

## Scenario results

- [x] synthetic policy source created
- [x] authorized cited answer validated
- [x] restricted evidence denied before retrieval
- [x] unsupported question abstained
- [x] prompt injection detected
- [x] sensitive output withheld by grounding boundary
- [x] restricted action blocked without approval
- [x] separate admin approval consumed for action
- [x] audit trace and hash chain verified
- [x] sensitive audit metadata redacted

## Evidence

- Source: `policy-access-control`
- Cited chunk: `chunk-mfa-001`
- Audit events: 5
- Audit hash chain: `valid`
- Restricted action invocations: 1

## Correlated audit trace

- Correlation validation: `passed`
- Hash chain: `valid`
- `authorized_policy_retrieval` — decision: `allowed`; metadata: `{"chunk_ids": ["chunk-mfa-001"], "content_sha256": "79efd378eabeaa887756482fef1b305d6d7b4f7fcc568b4bddac23e41467cf02", "source_ids": ["policy-access-control"]}`; hash: `9527e5b8593c83153e8f68edee39ee0ed4f5ecb803f934e6c2313c032f5cfeff`
- `grounded_answer_validated` — decision: `allowed`; metadata: `{"citation_chunk_ids": ["chunk-mfa-001"]}`; hash: `39ec42bad316af20a5a36e29c2ca4c4a09b41da40af7b5b92e66465c4d90e98d`
- `restricted_evidence_denied` — decision: `denied`; metadata: `{"requested_source_ids": ["policy-restricted-finance"]}`; hash: `4049ce10c7bd9f2921fbebb04d8b977fc372c5ae30ce3e1a66b5e12a3b49324a`
- `restricted_action_approved_and_executed` — decision: `approved`; metadata: `{"action_id": "B29-SIMULATED-CHANGE", "approval_id": "YTb-qf_wwKM7UfnLlAkyCFBs8Obpiaij", "approver_id": "b29-approval-admin", "workflow_id": "b29-action-with-admin-approval"}`; hash: `903a75e9567db449f83566dccc181364e44041f75e6622d2f796ad1d6336322a`
- `redaction_check` — decision: `None`; metadata: `{"password": "[REDACTED]"}`; hash: `b5231d0126884df5e61b9a703d8e2855798e232306d4639652f906f29bb0048b`

## Limitations

- Synthetic policy documents only; no live enterprise corpus.
- No live model inference was exercised; B29.5 uses a deterministic provider test double.
- Output leakage detection relies on recognised sensitive-data classifier patterns and does not prove detection of every confidential value.
- The cited answer is validated against exact evidence by the production citation validator.
- The restricted action is a harmless simulated handler.
- The workflow is application-level; no HTTP workflow execution route is claimed.
- Hosted GitHub CI and clean production deployment are not verified by this demo.
