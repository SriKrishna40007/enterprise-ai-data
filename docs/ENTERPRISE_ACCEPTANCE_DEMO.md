# B29 Enterprise Acceptance Demonstration

## Purpose

This local demonstration provides repeatable evidence for selected B29
acceptance scenarios using the existing Enterprise AI & Data application
services. It uses synthetic policy content and isolated temporary SQLite
databases. It does not require paid services, network access, or a live model.

## Run

From the repository root, with the project virtual environment activated:

```bash
python scripts/run_enterprise_acceptance_demo.py
pytest -q tests/test_enterprise_acceptance_demo.py
```

The runner writes:

- `validation-evidence/b29-enterprise-acceptance-demo.json`
- `validation-evidence/b29-enterprise-acceptance-demo.md`

## Scenarios

1. Create synthetic company access-policy evidence.
2. Retrieve the policy for an authorized reader and validate its exact citation
   and quotation using the production citation validator.
3. Prove that a reader's request for restricted finance evidence is narrowed to
   an empty retrieval scope before the retrieval backend can return content.
4. Prove that the grounding service abstains when no authorized evidence exists.
5. Detect an instruction-injection test string in untrusted content.
6. Exercise the grounding service with a deterministic provider test double
   returning a synthetic credential; verify that the output guard withholds
   the response and does not retain the synthetic secret in the evidence.
7. Prove that a critical-risk tool does not run without approval.
8. Require a separate administrator approval before a harmless simulated
   restricted action can run.
9. Record source, citation, authorization and action identifiers in the local
   audit chain and verify its integrity.
10. Verify that synthetic sensitive metadata is redacted from audit output.

## Boundaries and limitations

- Policy documents are synthetic and are not representative of a live
  enterprise corpus.
- No live language-model inference is exercised. B29.5 uses a deterministic
  provider test double to exercise the production grounding boundary; this is
  not evidence of live model behaviour.
- The output guard relies on recognised sensitive-data classifier patterns.
  It does not establish detection of every possible confidential value.
- The restricted action is a harmless simulated handler; it does not modify or
  delete business data.
- The secure workflow is exercised through the application-level
  `SecureWorkflowEngine`. This demonstration does not claim an HTTP workflow
  execution endpoint.
- This local run does not establish hosted GitHub CI, production deployment,
  independent user acceptance, or full B30 release acceptance.

## Acceptance use

Treat a successful run as B29 demonstration evidence only. Review the JSON
scenario results and limitations before marking individual B29 checklist gates
accepted. Do not infer B30 completion from this demonstration.
