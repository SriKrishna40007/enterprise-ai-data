# B30.2 — Project B Final Local Validation

Date: 29 November 2026
Status: Accepted — local validation

## Validation results

- Full Project B test suite: 609 passed.
- Dependency consistency: `pip check` passed.
- Dependency vulnerability audit: `pip_audit -r requirements.lock.txt --no-deps` reported no known vulnerabilities.
- Ruff lint: passed.
- Ruff formatting: passed.
- Reproducible build validation: independent wheel and source archive builds produced byte-identical artifacts.
- B16 evaluation: six deterministic local evaluation cases passed. Retrieval, citation, abstention, agent, and security metrics were recorded in the B16 evaluation result.

## Evidence references

- `validation-evidence/b27/final-local-validation-20261129.log`
- `validation-evidence/b27/local-validation-20261129.log`
- `validation-evidence/b27/partial-acceptance-20261129.md`
- `validation-evidence/b27/final-reproducibility-20261129/`
- `validation-evidence/evaluation-runs/b16-20261125T161408965425Z/result.md`

## Scope and limitations

- B16 evaluation uses deterministic local fixtures; it does not establish live-model or production performance.
- Dependency audit used `--no-deps`; the result is limited to the audited locked requirements.
- This acceptance records local validation only. It does not claim hosted GitHub Actions success.
- B27.2 and B27.6 remain pending hosted CI validation.
- No commit, push, tag, or release was created.
