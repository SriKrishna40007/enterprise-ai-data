# CI and Reproducible Local Setup

## Environment contract

- Python: 3.13.x
- Java: 17 for PySpark workloads and tests
- Build backend: setuptools 80.9.0, isolated by `pyproject.toml`
- Runtime and development dependencies: `requirements.lock.txt`
- CPU-only PyTorch: `requirements-torch.lock.txt`
- Default model provider: local Ollama; no model server is required for API health checks or the automated test suite
- CI does not use paid inference services, cloud model credentials, or AWS

## Clean installation — Windows / Git Bash

From the repository root:

```bash
py -3.13 -m venv .venv
source .venv/Scripts/activate
python -m pip install --upgrade pip==26.3
python -m pip install -r requirements.lock.txt
python -m pip install -r requirements-torch.lock.txt
python -m pip install --no-deps -e .
python -m pip check
```

Install Java 17 separately if running the Spark test suite. Use the project's
existing Hadoop/Java setup instructions where required on Windows.

## Clean installation — Linux

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip==26.3
python -m pip install -r requirements.lock.txt
python -m pip install -r requirements-torch.lock.txt
python -m pip install --no-deps -e .
python -m pip check
```

Install a Java 17 runtime before running Spark tests.

## Validation commands

```bash
python -m pip_audit -r requirements.lock.txt --no-deps
python -m ruff check src tests
python -m ruff format --check src tests
python -m pytest -q
python -m build
```

The PyPI lock is audited separately from the custom CPU-only PyTorch wheel.
The latter is sourced from the PyTorch CPU package index and is not represented
as covered by the PyPI vulnerability audit.

## Local API smoke test

```bash
python -m uvicorn enterprise_ai_data.api.main:app --host 127.0.0.1 --port 8000
```

In another terminal:

```bash
curl --fail http://127.0.0.1:8000/health
```

The API health endpoint verifies application process health. It does not
claim that Ollama, a vector store, or other optional external services are ready.

## CI workflow

`.github/workflows/ci.yml` runs on pushes, pull requests, and manual dispatch.
It installs pinned dependencies in a fresh GitHub-hosted Ubuntu environment,
uses Java 17 for Spark, audits PyPI dependencies, checks Ruff and formatting,
runs the complete test suite, builds source and wheel distributions, and
starts the API for a health check.

Model downloads and paid inference are disabled in CI. Tests must use the
existing deterministic mock providers and fixtures. Build artifacts are
retained by the workflow for seven days.

## Updating dependencies

Update `pyproject.toml` first, then resolve and test the dependency set in a
clean Python 3.13 environment. Regenerate the lock files only after validating
the full suite and security audit. Keep CPU-only PyTorch in its separate lock.
