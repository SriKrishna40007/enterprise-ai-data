import json
from types import SimpleNamespace

import pytest

from enterprise_ai_data.monitoring import MonitoringService


@pytest.fixture
def monitoring(tmp_path):
    return MonitoringService(tmp_path / "monitoring.sqlite3")


def test_records_and_summarizes_success_and_failure(monitoring):
    monitoring.record_event(
        component="retrieval",
        operation="search",
        status="success",
        duration_ms=10,
    )
    monitoring.record_event(
        component="retrieval",
        operation="search",
        status="failure",
        duration_ms=30,
    )

    result = monitoring.summary()

    assert result["total_events"] == 2
    assert result["successes"] == 1
    assert result["failures"] == 1
    assert result["average_latency_ms"] == 20
    assert result["max_latency_ms"] == 30
    assert result["p95_latency_ms"] == 30


def test_records_api_status_latency_and_sanitized_path(monitoring):
    event_id = monitoring.record_request(
        method="get",
        path="/documents/12345678901234567890",
        status_code=503,
        duration_ms=42.5,
        request_id="request-123",
    )

    event = monitoring.export_diagnostics()["events"][0]

    assert event["request_id"] == "request-123"
    assert event["operation"] == "GET /documents/:id"
    assert event["status"] == "failure"
    assert event["duration_ms"] == 42.5
    assert event["metadata"] == {"status_code": 503}
    assert event_id


def test_records_successful_batch_result(monitoring):
    result = SimpleNamespace(
        status="completed",
        processed=10,
        unchanged=2,
        rejected=1,
        withdrawn=0,
        pending=0,
    )

    monitoring.record_batch_result(result, duration_ms=125)

    event = monitoring.export_diagnostics()["events"][0]
    assert event["component"] == "ingestion"
    assert event["status"] == "success"
    assert event["metadata"] == {
        "processed": 10,
        "unchanged": 2,
        "rejected": 1,
        "withdrawn": 0,
        "pending": 0,
    }


@pytest.mark.parametrize(
    "status,pending",
    [("failed", 0), ("error", 0), ("completed", 2)],
)
def test_records_failed_or_incomplete_batch(monitoring, status, pending):
    result = SimpleNamespace(
        status=status,
        processed=3,
        unchanged=0,
        rejected=0,
        withdrawn=0,
        pending=pending,
    )

    monitoring.record_batch_result(result)

    assert monitoring.summary()["failures"] == 1


def test_evaluation_records_allowlisted_nested_metrics(monitoring):
    monitoring.record_evaluation(
        {
            "summary": {
                "precision_at_k": {"mean": 0.9, "count": 2},
                "mean_reciprocal_rank": {"mean": 0.85, "count": 2},
                "task_success_rate": {"mean": 1.0, "count": 1},
                "private_metric": {"mean": 0.5, "count": 1},
                "private_text": "must not be stored",
            }
        }
    )

    event = monitoring.export_diagnostics()["events"][0]
    assert event["component"] == "evaluation"
    assert event["metadata"] == {
        "metric_precision_at_k_mean": 0.9,
        "metric_precision_at_k_count": 2,
        "metric_mean_reciprocal_rank_mean": 0.85,
        "metric_mean_reciprocal_rank_count": 2,
        "metric_task_success_rate_mean": 1.0,
        "metric_task_success_rate_count": 1,
    }
    assert "private_text" not in json.dumps(event)
    assert "private_metric" not in json.dumps(event)


def test_sensitive_or_unapproved_metadata_is_not_persisted(monitoring):
    monitoring.record_event(
        component="api",
        operation="request",
        status="success",
        metadata={
            "status_code": 200,
            "user_email": "person@example.com",
            "prompt": "private prompt",
            "document_text": "private document",
            "arbitrary": "value",
        },
    )

    event = monitoring.export_diagnostics()["events"][0]
    assert event["metadata"] == {"status_code": 200}
    assert "person@example.com" not in json.dumps(event)
    assert "private prompt" not in json.dumps(event)
    assert "private document" not in json.dumps(event)


def test_track_records_success_and_failure_without_masking_exception(monitoring):
    with monitoring.track("orchestration", "execute"):
        pass

    with pytest.raises(RuntimeError, match="component failed"):
        with monitoring.track("orchestration", "execute"):
            raise RuntimeError("component failed")

    result = monitoring.summary()
    assert result["total_events"] == 2
    assert result["successes"] == 1
    assert result["failures"] == 1


def test_events_persist_across_service_instances(tmp_path):
    database = tmp_path / "monitoring.sqlite3"
    first = MonitoringService(database)
    first.record_event(
        component="ingestion",
        operation="batch",
        status="success",
    )

    second = MonitoringService(database)
    assert second.summary()["total_events"] == 1


def test_rejects_invalid_status_and_negative_duration(monitoring):
    with pytest.raises(ValueError, match="status"):
        monitoring.record_event(
            component="api",
            operation="request",
            status="unknown",
        )

    with pytest.raises(ValueError, match="negative"):
        monitoring.record_event(
            component="api",
            operation="request",
            status="success",
            duration_ms=-1,
        )


@pytest.mark.parametrize(
    "component,operation",
    [("", "request"), ("api", ""), (" ", "request")],
)
def test_rejects_empty_component_or_operation(monitoring, component, operation):
    with pytest.raises(ValueError, match="required"):
        monitoring.record_event(
            component=component,
            operation=operation,
            status="success",
        )


def test_exports_portable_diagnostic_snapshot(monitoring):
    monitoring.record_event(
        component="retrieval",
        operation="search",
        status="success",
        duration_ms=12,
    )

    snapshot = monitoring.export_diagnostics()

    assert snapshot["schema_version"] == "1.0"
    assert snapshot["summary"]["total_events"] == 1
    assert len(snapshot["events"]) == 1
    assert snapshot["events"][0]["status"] == "success"


def test_diagnostic_export_retains_failure_evidence_after_restart(tmp_path):
    database = tmp_path / "monitoring.sqlite3"
    first = MonitoringService(database)

    first.record_event(
        component="retrieval",
        operation="search",
        status="failure",
        duration_ms=87.5,
        request_id="request-recovery-001",
        metadata={
            "records_in": 4,
            "document_text": "confidential content",
            "api_key": "secret-value",
        },
    )

    restarted = MonitoringService(database)
    snapshot = restarted.export_diagnostics()

    assert snapshot["schema_version"] == "1.0"
    assert snapshot["summary"]["failures"] == 1
    assert len(snapshot["events"]) == 1

    event = snapshot["events"][0]
    assert event["request_id"] == "request-recovery-001"
    assert event["component"] == "retrieval"
    assert event["operation"] == "search"
    assert event["status"] == "failure"
    assert event["duration_ms"] == 87.5
    assert event["metadata"] == {"records_in": 4}

    exported = json.dumps(snapshot)
    assert "confidential content" not in exported
    assert "secret-value" not in exported


def test_failure_classification_excludes_exception_message(monitoring):
    with pytest.raises(RuntimeError, match="sensitive failure detail"):
        with monitoring.track("orchestration", "execute"):
            raise RuntimeError("sensitive failure detail and secret-token")

    event = monitoring.export_diagnostics()["events"][0]

    assert event["status"] == "failure"
    assert event["metadata"] == {"error_type": "RuntimeError"}

    exported = json.dumps(event)
    assert "sensitive failure detail" not in exported
    assert "secret-token" not in exported


def test_error_type_metadata_rejects_malformed_values(monitoring):
    monitoring.record_event(
        component="api",
        operation="request",
        status="failure",
        metadata={"error_type": "Runtime Error; secret-token"},
    )

    event = monitoring.export_diagnostics()["events"][0]
    assert event["metadata"] == {}


def test_throughput_uses_subsecond_event_spacing(monitoring):
    first = monitoring.record_event(component="api", operation="first", status="success")
    second = monitoring.record_event(component="api", operation="second", status="success")

    with monitoring._connect() as connection:
        connection.execute(
            "UPDATE operational_events SET occurred_at = ? WHERE event_id = ?",
            ("2026-11-21T10:00:00.000000+00:00", first),
        )
        connection.execute(
            "UPDATE operational_events SET occurred_at = ? WHERE event_id = ?",
            ("2026-11-21T10:00:00.250000+00:00", second),
        )

    assert monitoring.summary()["throughput_events_per_second"] == 8.0


def test_throughput_returns_zero_for_zero_duration_window(monitoring):
    first = monitoring.record_event(component="api", operation="first", status="success")
    second = monitoring.record_event(component="api", operation="second", status="success")

    with monitoring._connect() as connection:
        connection.execute(
            "UPDATE operational_events SET occurred_at = ? WHERE event_id IN (?, ?)",
            ("2026-11-21T10:00:00.000000+00:00", first, second),
        )

    assert monitoring.summary()["throughput_events_per_second"] == 0.0


def test_throughput_supports_legacy_naive_timestamps(monitoring):
    first = monitoring.record_event(component="api", operation="first", status="success")
    second = monitoring.record_event(component="api", operation="second", status="success")

    with monitoring._connect() as connection:
        connection.execute(
            "UPDATE operational_events SET occurred_at = ? WHERE event_id = ?",
            ("2026-11-21T10:00:00", first),
        )
        connection.execute(
            "UPDATE operational_events SET occurred_at = ? WHERE event_id = ?",
            ("2026-11-21T10:00:02", second),
        )

    assert monitoring.summary()["throughput_events_per_second"] == 1.0
