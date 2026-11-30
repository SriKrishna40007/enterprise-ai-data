# Retry, Failure and Idempotency

## Retry classification

Workflow retries are limited to explicitly configured exception types.
The default retryable types are `TimeoutError` and `ConnectionError`.
Workflow validation errors and other exceptions are not retried.

## Bounded backoff

`WorkflowEngine` supports configurable retry settings:

- `max_retries`: maximum retries after the initial attempt.
- `retry_initial_delay_seconds`: delay before the first retry.
- `retry_backoff_multiplier`: multiplier applied after each retry delay.
- `retry_max_delay_seconds`: upper bound for each delay.
- `sleeper`: injectable delay function for deterministic tests.

The delay sequence is exponential and capped. Retry count and tool-call
limits remain independently enforced.

## Side-effecting tools

`SecureWorkflowEngine` deliberately configures zero automatic retries and
an empty retryable-exception tuple. This prevents automatic replay of
side-effecting tools. Interrupted execution still requires explicit replay.

## Batch failure isolation and recovery

Batch ingestion persists each item's status and error information. A failed
item can be investigated and resumed explicitly. Deterministic record IDs
allow recovery after ingestion has committed but before the batch checkpoint
has been recorded. Existing records are reused rather than ingested again.

Completed batches are idempotent. A repeated execution with the same
manifest returns the completed result; a changed manifest cannot reuse the
same batch identity.

## Validation evidence

The automated tests cover bounded retry counts, exponential delay and cap,
non-retryable failures, invalid retry configuration, interrupted execution,
batch resume and duplicate prevention. Acceptance requires the focused and
full test suites, lint, formatting, compilation and working-tree checks.
