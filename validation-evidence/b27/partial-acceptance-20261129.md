# B27 — CI/CD and Reproducible Deployment
## Local Validation Record — 29 November 2026

### Verified
- B27.1: GitHub Actions CI workflow configured for Python 3.13 and Java 17.
- B27.3: Two independent builds produced byte-identical source archives and wheels. SHA256: sdist `626936eb77cf77e1310b5acb56b47afaa00f9a246aa922881913434f631f01ff`; wheel `c8b1ca19e6c2bd7c48d7ef0485d62869fa85e3eb2d6182faa1497a51a30bec05`. Evidence: `validation-evidence/b27/final-reproducibility-20261129/`.
- B27.4: Local service, model setup, dependencies and validation documented in docs/CI_AND_REPRODUCIBLE_SETUP.md.
- B27.5: Fresh virtual environment installation passed; `pip check`, package version verification, FastAPI application import and live `/health` endpoint check all passed. API response: `{"status":"ok","service":"enterprise-ai-data"}`. Log: `validation-evidence/b27/clean-install-api.log`.
- Dependency consistency: pip check passed.
- Dependency security audit: pip-audit reported no known vulnerabilities.
- Ruff lint: passed.
- Ruff format: passed.
- Full test suite: 609 passed in 229.87 seconds with Windows Hadoop configuration.
- Source distribution and wheel build: passed.
- Git diff whitespace validation: passed.

### Pending
- B27.2: Hosted CI dependency/security audit execution.
- B27.6: Hosted CI execution confirming no paid inference dependency.

### Environment note
Local PySpark tests require HADOOP_HOME to point to the compatible
Windows Hadoop installation containing winutils.exe and hadoop.dll.
The test run completed successfully. A Py4J logging warning appeared
during interpreter shutdown after pytest reported all tests passed.

### Governance
No commits, pushes, tags or intermediate releases created.
B27.3 and B27.5 are locally validated. The CI build step now sets `SOURCE_DATE_EPOCH` before building and normalizing artifacts.
B27.2 and B27.6 remain pending until the consolidated programme push and successful hosted GitHub Actions execution.
