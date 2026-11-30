"""Acceptance tests for the local B29 demonstration."""

import importlib.util
from pathlib import Path

DEMO_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_enterprise_acceptance_demo.py"
SPEC = importlib.util.spec_from_file_location("b29_acceptance_demo", DEMO_PATH)
assert SPEC is not None and SPEC.loader is not None
DEMO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DEMO)
run_demo = DEMO.run_demo


def test_b29_enterprise_acceptance_demo_passes_and_persists_evidence(tmp_path):
    evidence = run_demo(tmp_path)

    assert evidence["all_scenarios_passed"] is True
    assert all(evidence["scenarios"].values())
    assert len(evidence["scenarios"]) == 10

    audit_trace = evidence["audit_trace"]
    assert audit_trace["correlation_passed"] is True
    assert all(audit_trace["correlation"].values())
    assert audit_trace["hash_chain_valid"] is True
    assert audit_trace["event_count"] == 5
    assert len(audit_trace["event_records"]) == 5
    assert all(
        event["request_id"] == audit_trace["request_id"] for event in audit_trace["event_records"]
    )

    event_by_type = {event["event_type"]: event for event in audit_trace["event_records"]}
    assert event_by_type["authorized_policy_retrieval"]["metadata"]["chunk_ids"] == [
        evidence["source_trace"]["chunk_id"]
    ]
    assert (
        event_by_type["grounded_answer_validated"]["metadata"]["citation_chunk_ids"]
        == evidence["source_trace"]["validated_citation_ids"]
    )
    assert event_by_type["restricted_evidence_denied"]["authorization_decision"] == "denied"
    assert (
        event_by_type["restricted_action_approved_and_executed"]["metadata"]["approval_id"]
        == evidence["action_trace"]["approval_id"]
    )
    assert (tmp_path / "b29-enterprise-acceptance-demo.json").is_file()
    assert (tmp_path / "b29-enterprise-acceptance-demo.md").is_file()

    guard = evidence["output_leakage_guard"]
    assert evidence["scenarios"]["sensitive_output_withheld_by_grounding_boundary"]
    assert guard["status"] == "insufficient_evidence"
    assert guard["reason"] == "sensitive_output_detected"
    assert guard["response_withheld"] is True
    assert guard["secret_absent_from_answer"] is True
    assert guard["provider_calls"] == 1
    assert "instruction_override" in guard["injection_findings"]
    assert guard["synthetic_secret_persisted"] is False

    retained_json = (tmp_path / "b29-enterprise-acceptance-demo.json").read_text(encoding="utf-8")
    retained_markdown = (tmp_path / "b29-enterprise-acceptance-demo.md").read_text(encoding="utf-8")
    assert "B29-OUTPUT-SECRET" not in retained_json
    assert "B29-OUTPUT-SECRET" not in retained_markdown
    assert "B29-DEMO-SECRET" not in retained_json
    assert "B29-DEMO-SECRET" not in retained_markdown


def test_b29_demo_does_not_claim_live_model_or_http_workflow(tmp_path):
    evidence = run_demo(tmp_path)

    assert "not_exercised" in evidence["model_execution"]
    assert "no HTTP workflow endpoint claimed" in evidence["workflow_boundary"]
    assert evidence["action_trace"]["handler_invocations"] == 1
