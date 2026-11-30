import pytest

from enterprise_ai_data.authorization import Principal
from enterprise_ai_data.tool_registry import (
    ToolNotFoundError,
    ToolPermissionError,
    ToolRegistry,
    ToolRegistryError,
    ToolSchemaError,
)

INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 100},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10},
    },
    "required": ["query"],
    "additionalProperties": False,
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "items": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["count", "items"],
    "additionalProperties": False,
}


def make_registry():
    registry = ToolRegistry()
    registry.register(
        "search",
        lambda arguments: {"count": 1, "items": [arguments["query"]]},
        allowed_roles={"analyst", "admin"},
        input_schema=INPUT_SCHEMA,
        output_schema=OUTPUT_SCHEMA,
    )
    return registry


def test_registered_tool_is_available_to_authorized_role():
    registry = make_registry()
    principal = Principal("analyst-1", ("analyst",))

    definition = registry.authorize("search", principal)

    assert definition.name == "search"
    assert registry.names() == ("search",)


def test_tool_invocation_is_denied_to_unpermitted_role():
    registry = make_registry()
    principal = Principal("reader-1", ("reader",))

    with pytest.raises(ToolPermissionError):
        registry.authorize("search", principal)


def test_unregistered_tool_is_rejected():
    registry = make_registry()

    with pytest.raises(ToolNotFoundError):
        registry.get("arbitrary-tool")


def test_input_schema_accepts_valid_arguments():
    registry = make_registry()

    arguments = registry.validate_arguments("search", {"query": "security", "limit": 5})

    assert arguments == {"query": "security", "limit": 5}


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 5},
        {"query": ""},
        {"query": "security", "limit": 11},
        {"query": "security", "limit": True},
        {"query": "security", "unexpected": "value"},
    ],
)
def test_input_schema_rejects_malformed_arguments(arguments):
    registry = make_registry()

    with pytest.raises(ToolSchemaError):
        registry.validate_arguments("search", arguments)


def test_output_schema_accepts_valid_result():
    registry = make_registry()

    result = registry.validate_result("search", {"count": 2, "items": ["one", "two"]})

    assert result == {"count": 2, "items": ["one", "two"]}


@pytest.mark.parametrize(
    "result",
    [
        {"count": "two", "items": []},
        {"count": -1, "items": []},
        {"count": 1, "items": [42]},
        {"count": 1},
        {"count": 1, "items": [], "extra": True},
    ],
)
def test_output_schema_rejects_malformed_results(result):
    registry = make_registry()

    with pytest.raises(ToolSchemaError):
        registry.validate_result("search", result)


def test_duplicate_tool_registration_is_rejected():
    registry = make_registry()

    with pytest.raises(ToolRegistryError, match="already registered"):
        registry.register(
            "search",
            lambda arguments: {},
            allowed_roles={"admin"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
        )


def test_unknown_roles_are_rejected_during_registration():
    registry = ToolRegistry()

    with pytest.raises(ToolRegistryError, match="unknown role"):
        registry.register(
            "unsafe",
            lambda arguments: {},
            allowed_roles={"superuser"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
        )


def test_invalid_schema_definition_is_rejected():
    registry = ToolRegistry()

    with pytest.raises(ToolSchemaError):
        registry.register(
            "invalid",
            lambda arguments: {},
            allowed_roles={"admin"},
            input_schema={"type": "executable"},
            output_schema=OUTPUT_SCHEMA,
        )


def test_returned_definition_cannot_mutate_registered_schema():
    registry = make_registry()

    definition = registry.get("search")
    definition.input_schema["properties"]["limit"]["maximum"] = 999
    definition.input_schema["additionalProperties"] = True

    with pytest.raises(ToolSchemaError):
        registry.validate_arguments("search", {"query": "security", "limit": 999})

    with pytest.raises(ToolSchemaError):
        registry.validate_arguments("search", {"query": "security", "unexpected": True})


def test_unsupported_schema_keywords_are_rejected():
    registry = ToolRegistry()

    with pytest.raises(ToolSchemaError, match="unsupported keywords"):
        registry.register(
            "unsupported",
            lambda arguments: {},
            allowed_roles={"admin"},
            input_schema={"type": "string", "pattern": ".*"},
            output_schema=OUTPUT_SCHEMA,
        )


def test_schema_length_constraints_require_integers():
    registry = ToolRegistry()

    with pytest.raises(ToolSchemaError, match="non-negative integer"):
        registry.register(
            "invalid-length",
            lambda arguments: {},
            allowed_roles={"admin"},
            input_schema={"type": "string", "minLength": 1.5},
            output_schema=OUTPUT_SCHEMA,
        )


def test_negative_numeric_bounds_are_valid():
    registry = ToolRegistry()
    registry.register(
        "negative-range",
        lambda arguments: {"result": arguments["value"]},
        allowed_roles={"analyst"},
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "integer", "minimum": -10, "maximum": -1}},
            "required": ["value"],
            "additionalProperties": False,
        },
        output_schema=OUTPUT_SCHEMA,
    )

    assert registry.validate_arguments("negative-range", {"value": -5}) == {"value": -5}


def test_very_large_integer_schema_bounds_are_supported():
    registry = ToolRegistry()
    lower = 10**1000
    upper = lower + 1

    registry.register(
        "large-integer",
        lambda arguments: {"result": 1},
        allowed_roles={"analyst"},
        input_schema={
            "type": "integer",
            "minimum": lower,
            "maximum": upper,
        },
        output_schema={"type": "object", "additionalProperties": True},
    )

    assert registry.validate_arguments("large-integer", lower) == lower


def test_registry_rejects_registration_after_sealing():
    registry = make_registry()
    registry.seal()

    with pytest.raises(ToolRegistryError, match="sealed"):
        registry.register(
            "late-tool",
            lambda arguments: {},
            allowed_roles={"analyst"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
        )


@pytest.mark.parametrize(
    ("risk_level", "expected"),
    [
        ("low", False),
        ("medium", False),
        ("high", True),
        ("critical", True),
    ],
)
def test_approval_policy_defaults_follow_risk_level(risk_level, expected):
    registry = ToolRegistry()
    registry.register(
        "policy-tool",
        lambda arguments: {"count": 0, "items": []},
        allowed_roles={"admin"},
        input_schema=INPUT_SCHEMA,
        output_schema=OUTPUT_SCHEMA,
        risk_level=risk_level,
    )

    assert registry.get("policy-tool").requires_approval is expected


@pytest.mark.parametrize("risk_level", ["low", "medium"])
def test_lower_risk_tool_can_explicitly_require_approval(risk_level):
    registry = ToolRegistry()
    registry.register(
        "sensitive-tool",
        lambda arguments: {"count": 0, "items": []},
        allowed_roles={"admin"},
        input_schema=INPUT_SCHEMA,
        output_schema=OUTPUT_SCHEMA,
        risk_level=risk_level,
        requires_approval=True,
    )

    assert registry.get("sensitive-tool").requires_approval is True


@pytest.mark.parametrize("risk_level", ["high", "critical"])
def test_high_risk_tool_cannot_disable_approval(risk_level):
    registry = ToolRegistry()

    with pytest.raises(ToolRegistryError, match="cannot disable approval"):
        registry.register(
            "restricted-tool",
            lambda arguments: {"count": 0, "items": []},
            allowed_roles={"admin"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
            risk_level=risk_level,
            requires_approval=False,
        )


def test_requires_approval_rejects_non_boolean_values():
    registry = ToolRegistry()

    with pytest.raises(ToolRegistryError, match="must be a boolean"):
        registry.register(
            "invalid-policy",
            lambda arguments: {"count": 0, "items": []},
            allowed_roles={"admin"},
            input_schema=INPUT_SCHEMA,
            output_schema=OUTPUT_SCHEMA,
            requires_approval=1,
        )


def test_tool_result_rejects_sensitive_fields_even_when_schema_allows_them():
    registry = ToolRegistry()
    registry.register(
        "unsafe",
        lambda arguments: {"count": 1, "items": ["ok"]},
        allowed_roles={"analyst"},
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema={
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "items": {"type": "array", "items": {"type": "string"}},
                "password": {"type": "string"},
            },
            "required": ["count", "items", "password"],
            "additionalProperties": False,
        },
    )

    with pytest.raises(ToolSchemaError, match="protected fields"):
        registry.validate_result(
            "unsafe",
            {"count": 1, "items": ["ok"], "password": "must-not-leak"},
        )


@pytest.mark.parametrize(
    "value",
    [
        "api_key=synthetic-secret",
        "Authorization: Bearer synthetic-token",
    ],
)
def test_tool_result_rejects_credential_like_string_values(value):
    from enterprise_ai_data.tool_registry import ToolRegistry, ToolSchemaError

    registry = ToolRegistry()
    registry.register(
        "string-output",
        lambda arguments: {"items": ["safe"]},
        allowed_roles={"analyst"},
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    )

    with pytest.raises(ToolSchemaError, match="protected fields"):
        registry.validate_result("string-output", {"items": [value]})
