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
- `authorized_policy_retrieval` — decision: `allowed`; metadata: `{"chunk_ids": ["chunk-mfa-001"], "content_sha256": "79efd378eabeaa887756482fef1b305d6d7b4f7fcc568b4bddac23e41467cf02", "source_ids": ["policy-access-control"]}`; hash: `efacea9c3acb53f4c20dec096a0f1421f2be05ecd5ec0d077e331133617f342e`
- `grounded_answer_validated` — decision: `allowed`; metadata: `{"citation_chunk_ids": ["chunk-mfa-001"]}`; hash: `139efc74451a9095d7b41b780a6f18b16131a3e1d9cd9a5b09d5bf15adc07ebe`
- `restricted_evidence_denied` — decision: `denied`; metadata: `{"requested_source_ids": ["policy-restricted-finance"]}`; hash: `d306baf8c45ef2aa262ffb10cd95c074e5822dc4dbe34babe4d8580b9193dbdc`
- `restricted_action_approved_and_executed` — decision: `approved`; metadata: `{"action_id": "B29-SIMULATED-CHANGE", "approval_id": "pBBF1tnGwS7Frg3wN1aejbqPec7gYwZg", "approver_id": "b29-approval-admin", "workflow_id": "b29-action-with-admin-approval"}`; hash: `50d96883ca8d563508d769da86bb367e83f9247bd8767f287c0fd09af240674b`
- `redaction_check` — decision: `None`; metadata: `{"password": "[REDACTED]"}`; hash: `db4615fe55262bbc9701f105e53038518668992a7d9242bf3f7926883340c07f`

## Limitations

- Synthetic policy documents only; no live enterprise corpus.
- No live model inference was exercised; B29.5 uses a deterministic provider test double.
- Output leakage detection relies on recognised sensitive-data classifier patterns and does not prove detection of every confidential value.
- The cited answer is validated against exact evidence by the production citation validator.
- The restricted action is a harmless simulated handler.
- The workflow is application-level; no HTTP workflow execution route is claimed.
- Hosted GitHub CI and clean production deployment are not verified by this demo.
