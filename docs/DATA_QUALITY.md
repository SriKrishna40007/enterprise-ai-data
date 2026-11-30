# B21 — Schema Validation and Data Quality

## Purpose

Provide reusable local schema validation, data-quality reporting, rejection
evidence and deterministic duplicate handling without cloud dependencies.

## Schema contracts

`FieldRule` defines:
- Required or optional fields.
- Accepted Python data types.
- Nullability.
- Numeric minimum and maximum.
- Optional allowed values.
- Optional regular-expression format constraints.

`DatasetSchema` defines a named collection of field rules, optional duplicate
key fields and whether undeclared fields are permitted. Invalid schema
definitions fail at construction time.

## Validation and rejection

`validate_dataset(records, schema)` validates each mapping and emits
structured issues with record ID, field, code, severity and message.
Malformed records, missing required values, disallowed nulls, invalid types,
non-finite numbers, range violations, invalid formats and unexpected fields
are rejected. Rejected records are retained as evidence in the report.

Boolean values are not accepted as integers merely because Python models
`bool` as a subclass of `int`.

## Duplicate handling

When key fields are configured, valid records are deduplicated in input order.
The first valid record is retained. Later records with the same key are
reported as duplicate warnings and excluded from output. Invalid records do
not enter duplicate detection.

## Count reconciliation

The report enforces:

- input = valid + rejected
- valid = output + duplicates

The JSON-serializable report contains accepted records, rejected evidence,
duplicate record IDs, issue details and all reconciliation counts.

## Validation

Run `python -m pytest tests/test_data_quality.py -v` for focused B21 tests.
Run the full Project B test suite before milestone acceptance.
