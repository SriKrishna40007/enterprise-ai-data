# Operational Monitoring and Recovery

## 1. Purpose

This guide describes local operational monitoring, failure investigation,
diagnostic evidence collection and recovery procedures for Enterprise AI and Data.

Monitoring is local-first and best-effort. It does not provide automatic
remediation, external alert delivery or a hosted observability service.

## 2. Architecture and storage

The `MonitoringService` persists operational events in SQLite.

Default database location:

`data/monitoring.sqlite3`

The location follows the configured `DATA_DIR` setting, which defaults to
`./data`.

Monitoring data is stored separately from application request content.
Events include:

- UTC event timestamp with microsecond precision.
- Optional request ID for correlation.
- Component and operation.
- Success or failure status.
- Optional operation duration in milliseconds.
- Approved operational metadata.

The monitoring service creates its SQLite tables and indexes when initialized.
The database should be treated as operational evidence and protected from
unauthorized access.

## 3. Health and readiness endpoints

| Endpoint | Purpose | Authentication |
|---|---|---|
| `GET /health` | Reports process health | None |
| `GET /ready` | Reports application initialization readiness | None |
| `GET /ops/metrics` | Returns aggregate operational metrics | Bearer token |

### Process health

`/health` returns a successful process-health response.

It does not verify SQLite availability, model-provider availability, vector
database connectivity, ingestion health or other downstream dependencies.
Do not interpret it as a complete dependency-health check.

### Application readiness

`/ready` reports whether application initialization has completed.
It returns HTTP 503 when the application is not ready.

### Operational metrics

`/ops/metrics` requires the configured service API token.

Configuration:
- `API_AUTH_TOKEN`: expected bearer token.
- `DATA_DIR`: monitoring database location; defaults to `./data`.

Authentication outcomes:
- Missing or invalid credentials: HTTP 401.
- Authentication not configured: HTTP 503.

Example requests from Git Bash:

```bash
curl -sS http://127.0.0.1:8000/health
curl -sS http://127.0.0.1:8000/ready
curl -sS \
  -H "Authorization: Bearer YOUR_CONFIGURED_API_TOKEN" \
  http://127.0.0.1:8000/ops/metrics

```
## 4. Metrics and event interpretation

The `/ops/metrics` summary includes:

| Metric | Meaning |
|---|---|
| `total_events` | Total recorded events |
| `successes` | Successful event count |
| `failures` | Failed event count |
| `average_latency_ms` | Average recorded duration |
| `max_latency_ms` | Maximum recorded duration |
| `p95_latency_ms` | 95th-percentile recorded duration |
| `throughput_events_per_second` | Events divided by elapsed observation time |
| `components` | Counts grouped by component, operation and status |
| `latest_failures` | Up to 20 recent failure records |

Latency uses events with recorded durations. Throughput uses the complete stored event history, not a rolling window. A zero-duration observation window returns `0.0`.

Batch monitoring captures processed, unchanged, rejected, withdrawn and pending counts.

Evaluation monitoring records approved numeric quality metrics when supplied by the evaluation runner.


## 5. Request correlation and failure investigation

API requests receive a request identifier. The identifier is included in the response headers and associated monitoring events, allowing related request and agent failures to be correlated.

For an unexpected API failure:
1. Capture the response status and request identifier.
2. Query the authenticated `/ops/metrics` endpoint.
3. Locate failure events with the matching request identifier.
4. Compare component, operation, status and error type.
5. Investigate the underlying application logs separately.

Monitoring records exception types, not exception messages. This reduces the risk of storing sensitive data in operational telemetry.

## 6. Diagnostic evidence export

`MonitoringService.export_diagnostics()` returns a privacy-filtered diagnostic snapshot containing the monitoring summary and ordered event records.

The export can be generated locally for investigation:

```python
import json
from pathlib import Path
from enterprise_ai_data.config import get_settings
from enterprise_ai_data.monitoring import MonitoringService

service = MonitoringService(
    Path(get_settings().data_dir) / "monitoring.sqlite3"
)
output = Path.home() / "monitoring-diagnostics.json"
output.write_text(
    json.dumps(service.export_diagnostics(), indent=2),
    encoding="utf-8",
)
print(output)

```

Keep exported diagnostic files private. They may contain operational metadata and request identifiers. Do not publish them or commit them to the repository.

The export is an explicit local operation; it is not an automatic backup or a hosted download endpoint.

## 7. Recovery procedures

### 7.1 Interrupted ingestion batch

1. Inspect the batch result and monitoring events.
2. Identify the failed batch and its recorded pending count.
3. Check the source manifest and batch identity before retrying.
4. Retry using the same batch identifier and unchanged input where the idempotency contract permits.
5. Confirm the retry outcome and verify processed, rejected and pending counts.
6. Preserve the failure and recovery events as diagnostic evidence.

A successful retry should be verified through the batch result and monitoring summary. Do not assume that a recorded failure was automatically recovered.

### 7.2 Retrieval or agent execution failure

1. Capture the request identifier and failure event.
2. Identify the component, operation and error type.
3. Inspect the relevant application logs and configuration.
4. Correct the underlying issue using the normal controlled change process.
5. Repeat the affected operation and validate its result.
6. Confirm that the recovery outcome is represented in monitoring evidence.

Monitoring is best-effort telemetry. A monitoring write failure does not itself repair or reverse the application operation.

## 8. Privacy and security controls

Operational monitoring is designed to avoid collecting application payloads or secrets.

- Metadata is restricted to approved operational fields.
- API paths are sanitized before recording.
- Exception types are recorded instead of exception messages.
- Request identifiers support correlation but should be treated as operational identifiers.
- Access to `/ops/metrics` requires the configured bearer token.
- Diagnostic exports must remain in a private location.

Do not add credentials, authorization headers, user content, prompts, document contents or other sensitive values to monitoring metadata.

## 9. Persistence and evidence handling

Monitoring events are persisted in a local SQLite database under the configured `DATA_DIR`.

The monitoring database is separate from the primary application data store. Protect it using appropriate filesystem permissions and include it in any separately managed local backup procedure when operational evidence must be retained.

The monitoring implementation does not provide automatic retention, rotation or backup. Manage database retention and backup according to the deployment's operational requirements.

## 10. Known limitations

The current implementation provides local operational monitoring, not a complete hosted observability platform.

- No automatic alert delivery or notification integration.
- No automatic remediation of failed components.
- No hosted dashboards or external telemetry service.
- Throughput is calculated from the stored event history, not a rolling time window.
- `/health` reports process health and does not establish that every dependency is healthy.
- Diagnostic export is a local Python operation, not an HTTP download endpoint.
- Monitoring writes are best-effort and must not be treated as proof that an application operation succeeded.

These limitations must be considered when deploying or operating the application.

## 11. Validation

Run the focused monitoring and integration tests:

```bash
python -m pytest tests/test_monitoring.py tests/test_batch_ingestion.py tests/test_api_authorization.py tests/test_transformations.py tests/evaluation/test_framework.py -q
python -m pytest -q
python -m ruff check src tests
python -m ruff format --check src tests
python -m compileall -q src tests
git diff --check
```
