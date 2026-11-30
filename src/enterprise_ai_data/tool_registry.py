"""Explicit, role-restricted registry for trusted application tools."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from enterprise_ai_data.authorization import Principal
from enterprise_ai_data.data_protection import contains_sensitive_data


class ToolRegistryError(Exception):
    """Base error for tool registry operations."""


class ToolNotFoundError(ToolRegistryError):
    """Raised when a tool is not explicitly registered."""


class ToolPermissionError(ToolRegistryError):
    """Raised when a principal lacks permission to invoke a tool."""


class ToolSchemaError(ToolRegistryError):
    """Raised when tool input or output violates its schema."""


ToolHandler = Callable[[dict[str, Any]], Any]

_ALLOWED_ROLES = frozenset({"admin", "analyst", "reader"})
_ALLOWED_SCHEMA_TYPES = frozenset(
    {"object", "array", "string", "integer", "number", "boolean", "null"}
)


def _json_data(value: Any, label: str) -> Any:
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ToolSchemaError(f"{label} must contain JSON-compatible data") from exc


def _validate_schema_definition(schema: Any, path: str = "schema") -> None:
    """Reject unsupported or ambiguous schema definitions."""
    if not isinstance(schema, dict):
        raise ToolSchemaError(f"{path} must be an object")

    schema_type = schema.get("type")
    if not isinstance(schema_type, str) or schema_type not in _ALLOWED_SCHEMA_TYPES:
        raise ToolSchemaError(f"{path}.type is missing or unsupported")

    common = {"type", "enum"}
    type_keys = {
        "object": {"properties", "required", "additionalProperties"},
        "array": {"items", "minItems", "maxItems"},
        "string": {"minLength", "maxLength"},
        "integer": {"minimum", "maximum"},
        "number": {"minimum", "maximum"},
        "boolean": set(),
        "null": set(),
    }
    allowed = common | type_keys[schema_type]
    unsupported = set(schema) - allowed
    if unsupported:
        raise ToolSchemaError(
            f"{path} contains unsupported keywords: {', '.join(sorted(unsupported))}"
        )

    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ToolSchemaError(f"{path}.enum must be a non-empty list")

    if schema_type == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional = schema.get("additionalProperties", False)

        if not isinstance(properties, dict):
            raise ToolSchemaError(f"{path}.properties must be an object")
        if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
            raise ToolSchemaError(f"{path}.required must be a list of strings")
        if len(required) != len(set(required)):
            raise ToolSchemaError(f"{path}.required cannot contain duplicates")
        if not isinstance(additional, bool):
            raise ToolSchemaError(f"{path}.additionalProperties must be a boolean")
        if any(key not in properties for key in required):
            raise ToolSchemaError(f"{path}.required contains an unknown property")

        for key, child in properties.items():
            if not isinstance(key, str):
                raise ToolSchemaError(f"{path}.properties keys must be strings")
            _validate_schema_definition(child, f"{path}.properties.{key}")

    if schema_type == "array":
        if "items" not in schema:
            raise ToolSchemaError(f"{path}.items is required")
        _validate_schema_definition(schema["items"], f"{path}.items")

    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        if key in schema:
            value = schema[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ToolSchemaError(f"{path}.{key} must be a non-negative integer")

    for key in ("minimum", "maximum"):
        if key in schema:
            value = schema[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or (isinstance(value, float) and not math.isfinite(value))
            ):
                raise ToolSchemaError(f"{path}.{key} must be a finite number")

    for minimum_key, maximum_key in (
        ("minLength", "maxLength"),
        ("minItems", "maxItems"),
        ("minimum", "maximum"),
    ):
        if (
            minimum_key in schema
            and maximum_key in schema
            and schema[minimum_key] > schema[maximum_key]
        ):
            raise ToolSchemaError(f"{path}.{minimum_key} cannot exceed {maximum_key}")


def validate_schema(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """Validate JSON data against the supported, deliberately small schema subset."""
    value = _json_data(value, path)
    expected = schema["type"]

    valid_type = {
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
        "null": lambda item: item is None,
    }[expected]

    if not valid_type(value):
        raise ToolSchemaError(f"{path} must be of type {expected}")

    if "enum" in schema and value not in schema["enum"]:
        raise ToolSchemaError(f"{path} is not an allowed value")

    if expected == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional = schema.get("additionalProperties", False)

        missing = [key for key in required if key not in value]
        if missing:
            raise ToolSchemaError(f"{path} is missing required properties")

        for key, item in value.items():
            if key not in properties:
                if not additional:
                    raise ToolSchemaError(f"{path}.{key} is not allowed")
                continue
            validate_schema(item, properties[key], f"{path}.{key}")

    elif expected == "array":
        if len(value) < schema.get("minItems", 0):
            raise ToolSchemaError(f"{path} contains too few items")
        if len(value) > schema.get("maxItems", float("inf")):
            raise ToolSchemaError(f"{path} contains too many items")
        for index, item in enumerate(value):
            validate_schema(item, schema["items"], f"{path}[{index}]")

    elif expected == "string":
        if len(value) < schema.get("minLength", 0):
            raise ToolSchemaError(f"{path} is too short")
        if len(value) > schema.get("maxLength", float("inf")):
            raise ToolSchemaError(f"{path} is too long")

    elif expected in {"integer", "number"}:
        if value < schema.get("minimum", float("-inf")):
            raise ToolSchemaError(f"{path} is below the minimum")
        if value > schema.get("maximum", float("inf")):
            raise ToolSchemaError(f"{path} exceeds the maximum")


@dataclass(frozen=True)
class ToolDefinition:
    """A trusted handler and its explicit access and data contracts."""

    name: str
    handler: ToolHandler
    allowed_roles: frozenset[str]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    risk_level: str
    requires_approval: bool


class ToolRegistry:
    """Allow-list of explicitly registered tools with role and schema checks."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._sealed = False

    def register(
        self,
        name: str,
        handler: ToolHandler,
        *,
        allowed_roles: set[str] | frozenset[str],
        input_schema: dict[str, Any],
        output_schema: dict[str, Any],
        risk_level: str = "low",
        requires_approval: bool | None = None,
    ) -> None:
        if self._sealed:
            raise ToolRegistryError("Tool registry is sealed; registration is closed")
        if not isinstance(name, str) or not name.strip():
            raise ToolRegistryError("Tool name must be a non-empty string")
        if name in self._tools:
            raise ToolRegistryError("Tool is already registered")
        if not callable(handler):
            raise ToolRegistryError("Tool handler must be callable")
        if not isinstance(allowed_roles, (set, frozenset)) or not allowed_roles:
            raise ToolRegistryError("At least one allowed role is required")
        if not allowed_roles.issubset(_ALLOWED_ROLES):
            raise ToolRegistryError("Tool contains an unknown role")

        if risk_level not in {"low", "medium", "high", "critical"}:
            raise ToolRegistryError("Risk level must be low, medium, high or critical")
        if requires_approval is not None and not isinstance(requires_approval, bool):
            raise ToolRegistryError("requires_approval must be a boolean or None")
        approval_required = (
            risk_level in {"high", "critical"} if requires_approval is None else requires_approval
        )
        if risk_level in {"high", "critical"} and not approval_required:
            raise ToolRegistryError("High- and critical-risk tools cannot disable approval")

        _validate_schema_definition(input_schema, "input_schema")
        _validate_schema_definition(output_schema, "output_schema")

        self._tools[name] = ToolDefinition(
            name=name,
            handler=handler,
            allowed_roles=frozenset(allowed_roles),
            input_schema=_json_data(input_schema, "Input schema"),
            output_schema=_json_data(output_schema, "Output schema"),
            risk_level=risk_level,
            requires_approval=approval_required,
        )

    def seal(self) -> None:
        """Prevent further tool registration after application setup."""
        self._sealed = True

    def get(self, name: str) -> ToolDefinition:
        try:
            definition = self._tools[name]
        except KeyError as exc:
            raise ToolNotFoundError("Tool is not registered") from exc

        # Never expose the registry's mutable schema dictionaries.
        return ToolDefinition(
            name=definition.name,
            handler=definition.handler,
            allowed_roles=definition.allowed_roles,
            input_schema=deepcopy(definition.input_schema),
            output_schema=deepcopy(definition.output_schema),
            risk_level=definition.risk_level,
            requires_approval=definition.requires_approval,
        )

    def authorize(self, name: str, principal: Principal) -> ToolDefinition:
        definition = self.get(name)
        if not isinstance(principal, Principal):
            raise ToolPermissionError("An authenticated principal is required")
        if not definition.allowed_roles.intersection(principal.roles):
            raise ToolPermissionError("Principal is not permitted to invoke this tool")
        return definition

    def validate_arguments(self, name: str, arguments: Any) -> dict[str, Any]:
        definition = self.get(name)
        validate_schema(arguments, definition.input_schema, "$.arguments")
        return _json_data(arguments, "Tool arguments")

    def validate_result(self, name: str, result: Any) -> Any:
        definition = self.get(name)
        if contains_sensitive_data(result):
            raise ToolSchemaError("Tool result contains protected fields")
        validate_schema(result, definition.output_schema, "$.result")
        return _json_data(result, "Tool result")

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))
