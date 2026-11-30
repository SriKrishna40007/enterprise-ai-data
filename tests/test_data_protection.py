import pytest

from enterprise_ai_data.data_protection import (
    contains_sensitive_data,
    contains_sensitive_fields,
    is_sensitive_field,
    redact_sensitive_data,
    redact_sensitive_text,
)


@pytest.mark.parametrize(
    "field",
    [
        "password",
        "API_KEY",
        "access-token",
        "client_secret",
        "recovery_phrase",
        "passport_number",
        "bank_account",
        "email",
        "email_address",
        "phone",
        "telephone",
        "mobile",
        "address",
        "street_address",
        "postal_code",
        "zip_code",
    ],
)
def test_sensitive_field_names_are_classified(field):
    assert is_sensitive_field(field)


@pytest.mark.parametrize("field", ["name", "description", "document_id", "status"])
def test_ordinary_field_names_are_not_classified(field):
    assert not is_sensitive_field(field)


def test_text_redacts_bearer_credentials_and_email_addresses():
    text = "Authorization: Bearer abc.def-token contact user@example.com"

    redacted = redact_sensitive_text(text)

    assert "abc.def-token" not in redacted
    assert "user@example.com" not in redacted
    assert "[REDACTED]" in redacted


def test_text_redacts_password_and_api_key_assignments():
    text = "password=hunter2 api_key:sk-test-secret"

    redacted = redact_sensitive_text(text)

    assert "hunter2" not in redacted
    assert "sk-test-secret" not in redacted


def test_structured_data_is_recursively_redacted_without_mutating_input():
    original = {
        "username": "analyst",
        "password": "do-not-leak",
        "metadata": {"api_key": "secret-value", "count": 2},
    }

    redacted = redact_sensitive_data(original)

    assert redacted == {
        "username": "analyst",
        "password": "[REDACTED]",
        "metadata": {"api_key": "[REDACTED]", "count": 2},
    }
    assert original["password"] == "do-not-leak"


def test_sensitive_fields_are_detected_recursively():
    assert contains_sensitive_fields({"metadata": [{"access_token": "x"}]})
    assert not contains_sensitive_fields({"metadata": [{"count": 2}]})


def test_non_string_text_input_fails_closed():
    with pytest.raises(TypeError):
        redact_sensitive_text(123)


def test_sensitive_text_values_are_detected_recursively():
    assert contains_sensitive_data({"metadata": [{"message": "api_key=synthetic-secret"}]})
    assert contains_sensitive_data({"items": ["Authorization: Bearer synthetic-token"]})
    assert not contains_sensitive_data({"description": "Ordinary non-sensitive application text"})
