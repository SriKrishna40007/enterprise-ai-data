"""Security tests for local identity and document authorization."""

import pytest

from enterprise_ai_data.authorization import (
    AuthenticationError,
    DocumentAuthorizationService,
    PermissionDenied,
    Principal,
)


@pytest.fixture
def auth(tmp_path):
    return DocumentAuthorizationService(tmp_path / "security" / "auth.sqlite3")


@pytest.fixture
def identities(auth):
    tokens = {
        "owner": auth.create_principal("owner", ("reader",)),
        "user": auth.create_principal("user", ("reader",)),
        "analyst": auth.create_principal("analyst", ("analyst",)),
        "admin": auth.create_principal("admin", ("admin",)),
    }
    return {name: auth.authenticate(token) for name, token in tokens.items()} | {"tokens": tokens}


def test_credentials_are_hashed(auth):
    token = auth.create_principal("alice")
    with auth._connect() as connection:
        row = connection.execute("SELECT token_hash FROM credentials").fetchone()
    assert row["token_hash"] != token
    assert len(row["token_hash"]) == 64
    assert auth.authenticate(token).principal_id == "alice"


def test_invalid_credentials_are_rejected(auth):
    with pytest.raises(AuthenticationError):
        auth.authenticate("invalid-token")


def test_revoked_credentials_are_rejected(auth):
    token = auth.create_principal("alice")
    auth.revoke_credentials("alice")
    with pytest.raises(AuthenticationError):
        auth.authenticate(token)


def test_inactive_principal_cannot_authenticate(auth):
    token = auth.create_principal("alice")
    auth.deactivate_principal("alice")
    with pytest.raises(AuthenticationError):
        auth.authenticate(token)


def test_unknown_roles_are_rejected(auth):
    with pytest.raises(ValueError):
        auth.create_principal("alice", ("superuser",))


def test_forged_principal_roles_do_not_escalate(auth, identities):
    auth.register_document("source-private", "owner")
    forged = Principal("user", ("admin",))
    assert auth.authorized_source_ids(forged) == ()


def test_owner_can_read_owned_document(auth, identities):
    auth.register_document("source-private", "owner")
    assert auth.authorized_source_ids(identities["owner"]) == ("source-private",)


def test_unrelated_user_cannot_read_document(auth, identities):
    auth.register_document("source-private", "owner")
    assert auth.authorized_source_ids(identities["user"]) == ()


def test_owner_can_grant_and_revoke_user_read(auth, identities):
    auth.register_document("source-shared", "owner")
    auth.grant_user_read(identities["owner"], "source-shared", "user")

    assert auth.authorized_source_ids(identities["user"]) == ("source-shared",)

    auth.revoke_user_read(identities["owner"], "source-shared", "user")
    assert auth.authorized_source_ids(identities["user"]) == ()


def test_role_grant_allows_matching_role(auth, identities):
    auth.register_document("source-analyst", "owner")
    auth.grant_role_read(identities["owner"], "source-analyst", "analyst")

    assert auth.authorized_source_ids(identities["analyst"]) == ("source-analyst",)
    assert auth.authorized_source_ids(identities["user"]) == ()


def test_role_grant_can_be_revoked(auth, identities):
    auth.register_document("source-analyst", "owner")
    auth.grant_role_read(identities["owner"], "source-analyst", "analyst")
    auth.revoke_role_read(identities["owner"], "source-analyst", "analyst")

    assert auth.authorized_source_ids(identities["analyst"]) == ()


def test_non_owner_cannot_grant_document_access(auth, identities):
    auth.register_document("source-private", "owner")

    with pytest.raises(PermissionDenied):
        auth.grant_user_read(identities["user"], "source-private", "analyst")


def test_admin_can_read_and_manage_documents(auth, identities):
    auth.register_document("source-one", "owner")
    auth.register_document("source-two", "user")

    assert auth.authorized_source_ids(identities["admin"]) == (
        "source-one",
        "source-two",
    )

    auth.grant_user_read(identities["admin"], "source-one", "analyst")
    assert auth.authorized_source_ids(identities["analyst"]) == ("source-one",)


def test_requested_scope_only_narrows_access(auth, identities):
    auth.register_document("source-one", "owner")
    auth.register_document("source-two", "owner")

    assert auth.authorized_source_ids(identities["user"], ["source-one", "source-two"]) == ()

    assert auth.authorized_source_ids(identities["owner"], ["source-two"]) == ("source-two",)


def test_inactive_principal_cannot_retain_document_access(auth, identities):
    auth.register_document("source-shared", "owner")
    auth.grant_user_read(identities["owner"], "source-shared", "user")
    auth.deactivate_principal("user")

    with pytest.raises(AuthenticationError):
        auth.authorized_source_ids(identities["user"])


def test_unknown_document_cannot_receive_grants(auth, identities):
    with pytest.raises(PermissionDenied):
        auth.grant_user_read(identities["owner"], "missing-source", "user")


def test_duplicate_document_registration_is_rejected(auth, identities):
    import sqlite3

    auth.register_document("source-one", "owner")
    with pytest.raises(sqlite3.IntegrityError):
        auth.register_document("source-one", "user")


def test_unknown_requested_source_does_not_grant_access(auth, identities):
    auth.register_document("source-one", "owner")

    assert auth.authorized_source_ids(
        identities["owner"],
        ["source-one", "source-does-not-exist"],
    ) == ("source-one",)


def test_malformed_requested_scope_is_rejected(auth, identities):
    with pytest.raises(ValueError):
        auth.authorized_source_ids(identities["owner"], "source-one")

    with pytest.raises(ValueError):
        auth.authorized_source_ids(identities["owner"], ["source-one", ""])


def test_empty_authorization_scope_fails_closed(auth, identities):
    assert auth.authorized_source_ids(identities["owner"]) == ()


def test_inactive_owner_cannot_register_document(auth):
    token = auth.create_principal("owner")
    principal = auth.authenticate(token)
    auth.deactivate_principal("owner")

    with pytest.raises(PermissionDenied):
        auth.register_document("source-one", principal.principal_id)


def test_role_grants_use_current_database_roles(auth, identities):
    auth.register_document("source-analyst", "owner")
    auth.grant_role_read(identities["owner"], "source-analyst", "analyst")

    # A forged role cannot be used to obtain a different identity's access.
    forged = Principal("user", ("analyst",))
    assert auth.authorized_source_ids(forged) == ()
