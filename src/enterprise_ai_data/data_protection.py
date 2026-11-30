"""Sensitive-data classification and safe redaction utilities."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "authorization",
        "credential",
        "private_key",
        "recovery_phrase",
        "recovery_mnemonic",
        "ssn",
        "social_security_number",
        "passport_number",
        "bank_account",
        "account_number",
        "payment_card",
        "card_number",
        "cvv",
        "date_of_birth",
        "email",
        "email_address",
        "phone",
        "telephone",
        "mobile",
        "address",
        "street_address",
        "postal_code",
        "zip_code",
    }
)

_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(
        r"(?i)\b(api[_-]?key|client[_-]?secret|access[_-]?token|"
        r"refresh[_-]?token|password|passwd|secret)\b"
        r"(\s*[:=]\s*)(['\"]?)[^\s,'\";]+"
    ),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)


def is_sensitive_field(name: str) -> bool:
    """Return whether a field name identifies a protected value."""
    if not isinstance(name, str):
        raise TypeError("Field name must be a string")
    normalized = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return normalized in _SENSITIVE_FIELD_NAMES


def redact_sensitive_text(value: str) -> str:
    """Redact common credential patterns and email addresses in text."""
    if not isinstance(value, str):
        raise TypeError("Value must be a string")

    result = value
    for pattern in _PATTERNS:
        if pattern.groups == 3:
            result = pattern.sub(r"\1\2[REDACTED]", result)
        else:
            result = pattern.sub("[REDACTED]", result)
    return result


def redact_sensitive_data(value: Any) -> Any:
    """Return a recursively redacted copy of JSON-like data."""
    if isinstance(value, Mapping):
        return {
            str(key): (
                "[REDACTED]" if is_sensitive_field(str(key)) else redact_sensitive_data(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_data(item) for item in value)
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


def contains_sensitive_fields(value: Any) -> bool:
    """Detect protected field names recursively in structured data."""
    if isinstance(value, Mapping):
        return any(
            is_sensitive_field(str(key)) or contains_sensitive_fields(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(contains_sensitive_fields(item) for item in value)
    return False


def contains_sensitive_data(value: Any) -> bool:
    """Detect protected field names and credential-like text recursively."""
    if contains_sensitive_fields(value):
        return True
    if isinstance(value, Mapping):
        return any(contains_sensitive_data(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_sensitive_data(item) for item in value)
    if isinstance(value, str):
        return redact_sensitive_text(value) != value
    return False
