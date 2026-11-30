# Enterprise AI & Data

A local-first enterprise AI and data platform demonstrating governed ingestion, authorized retrieval, grounded answers, secure orchestration, auditability, evaluation, and lakehouse processing.

## Capabilities
- Governed document ingestion and authorized retrieval.
- Grounded answers with evidence provenance.
- Configurable model-provider integration.
- Approval-controlled actions and registered tools.
- Audit events, request correlation, and integrity verification.
- Data protection, prompt-injection safeguards, and monitoring.
- Bronze/Silver/Gold lakehouse processing and lineage.
- Deterministic evaluation and acceptance demonstrations.

## API
FastAPI provides health/readiness, operational metrics, model generation, sessions, document ingestion, answer generation, approvals, audit, and administration endpoints.

Query validation does not perform retrieval or model generation. Secure workflow execution is provided by the application-level workflow engine; there is no general HTTP workflow execution endpoint in this release candidate.

## Setup
Use Python 3.13 and Git Bash.

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.lock.txt
python -m pip check

## Run
Start the API from the activated project virtual environment:

    python -m uvicorn enterprise_ai_data.api.main:app --host 127.0.0.1 --port 8000

Health endpoint: http://127.0.0.1:8000/health

## Validation
Run the project test suite and quality checks from the activated virtual environment:

    python -m pytest -q
    ruff check .
    ruff format --check .
    python -m pip check

## Documentation
- docs/ARCHITECTURE.md: system components and data flows.
- docs/CI_AND_REPRODUCIBLE_SETUP.md: CI and reproducible setup.
- docs/ENTERPRISE_ACCEPTANCE_DEMO.md: acceptance walkthrough.
- docs/LAKEHOUSE_ARCHITECTURE.md: lakehouse design.
- docs/LINEAGE_AND_GOVERNANCE.md: lineage and governance.
- docs/AUDIT_AND_TRACEABILITY.md: audit and traceability.
- docs/OPERATIONAL_MONITORING_AND_RECOVERY.md: operations and recovery.
- docs/PROMPT_INJECTION_LIMITATIONS.md: security limitations.

## Release status
This repository is undergoing final acceptance and release-candidate stabilization. The package metadata version is separate from the planned programme release version. This document does not assert that v1.0.0 has been released.
