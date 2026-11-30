"""Tests for B23 immutable schema versioning and compatibility."""

import pytest

from enterprise_ai_data.data_quality import DatasetSchema, FieldRule
from enterprise_ai_data.schema_evolution import (
    SchemaCompatibilityError,
    SchemaRegistry,
)


@pytest.fixture
def registry(tmp_path):
    return SchemaRegistry(tmp_path / "schemas.sqlite3")


def base_schema():
    return DatasetSchema(
        name="customer",
        fields=(
            FieldRule("customer_id", str),
            FieldRule("age", int, required=False, nullable=True, minimum=0),
            FieldRule("status", str, allowed_values=("active", "inactive")),
        ),
        key_fields=("customer_id",),
    )


def test_register_and_retrieve_initial_schema(registry):
    registered = registry.register(base_schema(), "1.0.0")

    assert registered.version == "1.0.0"
    assert registered.compatibility == "initial"
    assert registered.schema == base_schema()
    assert len(registered.fingerprint) == 64
    assert registry.get_latest("customer") == registered


def test_compatible_optional_field_addition(registry):
    original = registry.register(base_schema(), "1.0.0")
    evolved = DatasetSchema(
        name="customer",
        fields=(
            *base_schema().fields,
            FieldRule("region", str, required=False),
        ),
        key_fields=("customer_id",),
    )

    registered = registry.register(evolved, "1.1.0")

    assert registered.compatibility == "backward-compatible"
    assert registered.fingerprint != original.fingerprint
    assert registry.get("customer", "1.0.0").schema == base_schema()
    assert registry.get_latest("customer").schema == evolved


def test_compatible_nullable_field_addition(registry):
    registry.register(base_schema(), "1.0.0")
    evolved = DatasetSchema(
        name="customer",
        fields=(
            *base_schema().fields,
            FieldRule("region", str, required=False, nullable=True),
        ),
        key_fields=("customer_id",),
    )

    registered = registry.register(evolved, "1.1.0")

    assert registered.compatibility == "backward-compatible"


def test_required_field_addition_is_rejected(registry):
    registry.register(base_schema(), "1.0.0")
    evolved = DatasetSchema(
        name="customer",
        fields=(
            *base_schema().fields,
            FieldRule("region", str),
        ),
        key_fields=("customer_id",),
    )

    with pytest.raises(SchemaCompatibilityError, match="Incompatible"):
        registry.register(evolved, "1.1.0")

    assert registry.get_latest("customer").version == "1.0.0"


@pytest.mark.parametrize(
    "changed_schema",
    [
        DatasetSchema(
            "customer",
            (
                FieldRule("customer_id", int),
                FieldRule("age", int, required=False, nullable=True, minimum=0),
                FieldRule("status", str, allowed_values=("active", "inactive")),
            ),
            key_fields=("customer_id",),
        ),
        DatasetSchema(
            "customer",
            (
                FieldRule("customer_id", str),
                FieldRule("age", int, required=False, nullable=False, minimum=0),
                FieldRule("status", str, allowed_values=("active", "inactive")),
            ),
            key_fields=("customer_id",),
        ),
        DatasetSchema(
            "customer",
            (
                FieldRule("customer_id", str),
                FieldRule("age", int, required=False, nullable=True, minimum=1),
                FieldRule("status", str, allowed_values=("active", "inactive")),
            ),
            key_fields=("customer_id",),
        ),
        DatasetSchema(
            "customer",
            (
                FieldRule("customer_id", str),
                FieldRule("age", int, required=False, nullable=True, minimum=0),
            ),
            key_fields=("customer_id",),
        ),
        DatasetSchema(
            "customer",
            (
                FieldRule("customer_id", str),
                FieldRule("age", int, required=False, nullable=True, minimum=0),
                FieldRule("status", str, allowed_values=("active", "inactive")),
            ),
            key_fields=(),
        ),
    ],
)
def test_breaking_changes_are_rejected(registry, changed_schema):
    registry.register(base_schema(), "1.0.0")

    with pytest.raises(SchemaCompatibilityError, match="Incompatible"):
        registry.register(changed_schema, "1.1.0")

    assert registry.get_latest("customer").version == "1.0.0"


def test_breaking_change_requires_explicit_new_major_version(registry):
    registry.register(base_schema(), "1.0.0")
    changed = DatasetSchema(
        name="customer",
        fields=(FieldRule("customer_id", int),),
        key_fields=("customer_id",),
    )

    with pytest.raises(SchemaCompatibilityError, match="new major"):
        registry.register(changed, "2.0.0")

    registered = registry.register(changed, "2.0.0", allow_breaking=True)

    assert registered.compatibility == "breaking"
    assert registry.get("customer", "1.0.0").schema == base_schema()
    assert registry.get("customer", "2.0.0").schema == changed


def test_same_version_cannot_be_modified(registry):
    registry.register(base_schema(), "1.0.0")
    changed = DatasetSchema(
        name="customer",
        fields=(FieldRule("customer_id", int),),
        key_fields=("customer_id",),
    )

    with pytest.raises(SchemaCompatibilityError, match="cannot be modified"):
        registry.register(changed, "1.0.0", allow_breaking=True)


def test_identical_schema_can_receive_patch_version(registry):
    registry.register(base_schema(), "1.0.0")
    patched = registry.register(base_schema(), "1.0.1")

    assert patched.compatibility == "patch"
    assert patched.fingerprint == registry.get("customer", "1.0.0").fingerprint


def test_compatible_addition_requires_higher_minor_version(registry):
    registry.register(base_schema(), "1.0.0")
    evolved = DatasetSchema(
        name="customer",
        fields=(*base_schema().fields, FieldRule("region", str, required=False)),
        key_fields=("customer_id",),
    )

    with pytest.raises(SchemaCompatibilityError, match="higher minor"):
        registry.register(evolved, "1.0.1")


def test_versions_must_increase(registry):
    registry.register(base_schema(), "1.0.0")

    with pytest.raises(SchemaCompatibilityError, match="greater"):
        registry.register(base_schema(), "0.9.9")


@pytest.mark.parametrize("version", ["1", "1.0", "v1.0.0", "01.0.0", "1.0.0-beta"])
def test_invalid_semantic_versions_are_rejected(registry, version):
    with pytest.raises(ValueError, match="major.minor.patch"):
        registry.register(base_schema(), version)


def test_historical_versions_survive_registry_reopen(tmp_path):
    database = tmp_path / "schemas.sqlite3"
    first = SchemaRegistry(database)
    first.register(base_schema(), "1.0.0")

    evolved = DatasetSchema(
        name="customer",
        fields=(*base_schema().fields, FieldRule("region", str, required=False)),
        key_fields=("customer_id",),
    )
    first.register(evolved, "1.1.0")

    reopened = SchemaRegistry(database)

    assert reopened.list_versions("customer") == ("1.0.0", "1.1.0")
    assert reopened.get("customer", "1.0.0").schema == base_schema()
    assert reopened.get("customer", "1.1.0").schema == evolved


def test_unknown_historical_version_raises_key_error(registry):
    with pytest.raises(KeyError, match="Unknown schema version"):
        registry.get("customer", "1.0.0")


def test_unknown_latest_schema_raises_key_error(registry):
    with pytest.raises(KeyError, match="Unknown schema"):
        registry.get_latest("missing")


def test_unsupported_python_field_type_is_rejected(registry):
    class CustomType:
        pass

    schema = DatasetSchema(
        name="unsupported",
        fields=(FieldRule("value", CustomType),),
    )

    with pytest.raises(ValueError, match="Unsupported schema field type"):
        registry.register(schema, "1.0.0")
