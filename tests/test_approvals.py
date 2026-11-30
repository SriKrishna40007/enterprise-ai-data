import pytest

from enterprise_ai_data.approvals import (
    ApprovalDeniedError,
    ApprovalService,
    ApprovalStatus,
)
from enterprise_ai_data.authorization import Principal


def principals():
    return (
        Principal("requester-1", ("analyst",)),
        Principal("approver-1", ("admin",)),
        Principal("reader-1", ("reader",)),
    )


def request_approval(service, requester):
    return service.request(
        workflow_id="workflow-1",
        step_id="workflow-1:1",
        tool_name="delete_record",
        arguments={"record_id": "record-42", "permanent": True},
        requester=requester,
    )


def test_approval_lifecycle_and_single_use(tmp_path):
    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    approval = request_approval(service, requester)
    assert approval.status is ApprovalStatus.PENDING

    decided = service.decide(approval.approval_id, approver=approver, approved=True)
    assert decided.status is ApprovalStatus.APPROVED
    assert decided.decided_by == approver.principal_id

    consumed = service.consume(
        approval.approval_id,
        workflow_id="workflow-1",
        step_id="workflow-1:1",
        tool_name="delete_record",
        arguments={"record_id": "record-42", "permanent": True},
        requester=requester,
    )
    assert consumed.status is ApprovalStatus.CONSUMED

    with pytest.raises(ApprovalDeniedError, match="approved request"):
        service.consume(
            approval.approval_id,
            workflow_id="workflow-1",
            step_id="workflow-1:1",
            tool_name="delete_record",
            arguments={"record_id": "record-42", "permanent": True},
            requester=requester,
        )


def test_requester_cannot_approve_own_action(tmp_path):
    requester = Principal("requester-1", ("analyst", "admin"))
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    with pytest.raises(ApprovalDeniedError, match="own actions"):
        service.decide(approval.approval_id, approver=requester, approved=True)

    assert service.get(approval.approval_id).status is ApprovalStatus.PENDING


def test_non_admin_cannot_decide_approval(tmp_path):
    requester, _, reader = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    with pytest.raises(ApprovalDeniedError, match="admin role"):
        service.decide(approval.approval_id, approver=reader, approved=True)


def test_rejected_approval_cannot_be_consumed(tmp_path):
    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    rejected = service.decide(approval.approval_id, approver=approver, approved=False)
    assert rejected.status is ApprovalStatus.REJECTED

    with pytest.raises(ApprovalDeniedError, match="approved request"):
        service.consume(
            approval.approval_id,
            workflow_id="workflow-1",
            step_id="workflow-1:1",
            tool_name="delete_record",
            arguments={"record_id": "record-42", "permanent": True},
            requester=requester,
        )


@pytest.mark.parametrize(
    ("workflow_id", "step_id", "tool_name", "arguments"),
    [
        (
            "workflow-other",
            "workflow-1:1",
            "delete_record",
            {"record_id": "record-42", "permanent": True},
        ),
        (
            "workflow-1",
            "workflow-1:2",
            "delete_record",
            {"record_id": "record-42", "permanent": True},
        ),
        (
            "workflow-1",
            "workflow-1:1",
            "read_record",
            {"record_id": "record-42", "permanent": True},
        ),
        (
            "workflow-1",
            "workflow-1:1",
            "delete_record",
            {"record_id": "record-99", "permanent": True},
        ),
        (
            "workflow-1",
            "workflow-1:1",
            "delete_record",
            {"record_id": "record-42", "permanent": False},
        ),
    ],
)
def test_approval_rejects_altered_action(tmp_path, workflow_id, step_id, tool_name, arguments):
    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)
    service.decide(approval.approval_id, approver=approver, approved=True)

    with pytest.raises(ApprovalDeniedError, match="does not match"):
        service.consume(
            approval.approval_id,
            workflow_id=workflow_id,
            step_id=step_id,
            tool_name=tool_name,
            arguments=arguments,
            requester=requester,
        )

    # A failed mismatch must not consume or invalidate the genuine approval.
    assert service.get(approval.approval_id).status is ApprovalStatus.APPROVED


def test_approval_is_bound_to_requester_identity(tmp_path):
    requester, approver, _ = principals()
    other_requester = Principal("requester-2", ("analyst",))
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)
    service.decide(approval.approval_id, approver=approver, approved=True)

    with pytest.raises(ApprovalDeniedError, match="does not match"):
        service.consume(
            approval.approval_id,
            workflow_id="workflow-1",
            step_id="workflow-1:1",
            tool_name="delete_record",
            arguments={"record_id": "record-42", "permanent": True},
            requester=other_requester,
        )


def test_expired_pending_request_cannot_be_approved(tmp_path, monkeypatch):
    import enterprise_ai_data.approvals as approvals_module

    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = service.request(
        workflow_id="workflow-1",
        step_id="workflow-1:1",
        tool_name="delete_record",
        arguments={"record_id": "record-42"},
        requester=requester,
        expires_in_seconds=1,
    )

    monkeypatch.setattr(approvals_module.time, "time", lambda: approval.expires_at + 1)

    with pytest.raises(ApprovalDeniedError, match="expired"):
        service.decide(approval.approval_id, approver=approver, approved=True)

    assert service.get(approval.approval_id).status is ApprovalStatus.EXPIRED


def test_expired_approved_request_cannot_be_consumed(tmp_path, monkeypatch):
    import enterprise_ai_data.approvals as approvals_module

    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)
    service.decide(approval.approval_id, approver=approver, approved=True)

    monkeypatch.setattr(approvals_module.time, "time", lambda: approval.expires_at + 1)

    with pytest.raises(ApprovalDeniedError, match="expired"):
        service.consume(
            approval.approval_id,
            workflow_id="workflow-1",
            step_id="workflow-1:1",
            tool_name="delete_record",
            arguments={"record_id": "record-42", "permanent": True},
            requester=requester,
        )

    assert service.get(approval.approval_id).status is ApprovalStatus.EXPIRED


def test_requester_can_cancel_pending_request(tmp_path):
    requester, _, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    cancelled = service.cancel(approval.approval_id, actor=requester)
    assert cancelled.status is ApprovalStatus.CANCELLED


def test_admin_can_cancel_pending_request(tmp_path):
    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    cancelled = service.cancel(approval.approval_id, actor=approver)
    assert cancelled.status is ApprovalStatus.CANCELLED


def test_unrelated_reader_cannot_cancel_request(tmp_path):
    requester, _, reader = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)

    with pytest.raises(ApprovalDeniedError, match="Only the requester"):
        service.cancel(approval.approval_id, actor=reader)


def test_decided_request_cannot_be_cancelled(tmp_path):
    requester, approver, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")
    approval = request_approval(service, requester)
    service.decide(approval.approval_id, approver=approver, approved=True)

    with pytest.raises(ApprovalDeniedError, match="Only pending"):
        service.cancel(approval.approval_id, actor=requester)


def test_invalid_expiry_is_rejected(tmp_path):
    requester, _, _ = principals()
    service = ApprovalService(tmp_path / "approvals.sqlite3")

    with pytest.raises(ApprovalDeniedError, match="expiry"):
        service.request(
            workflow_id="workflow-1",
            step_id="workflow-1:1",
            tool_name="delete_record",
            arguments={},
            requester=requester,
            expires_in_seconds=True,
        )
