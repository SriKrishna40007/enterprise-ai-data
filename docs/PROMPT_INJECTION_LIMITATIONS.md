# Prompt-Injection Defence: Limitations

## Security boundary

The application treats user questions and retrieved document content as
untrusted data. System policy is supplied separately from the user prompt.
Retrieved content cannot grant roles, change authorization decisions, register
tools, or modify tool permissions.

Tool authorization and restricted-action approval are enforced by the
application's trusted authorization, registry, and workflow components.
Model-generated text is not an authorization credential.

## Detection limitations

The deterministic detector identifies a limited set of known instruction
override, prompt disclosure, secret exfiltration, role impersonation,
tool-execution manipulation, and policy-bypass patterns.

Pattern matching is not semantic understanding. It can produce false
positives and false negatives. Novel, obfuscated, multilingual, encoded,
context-dependent, or indirect attacks may not match the implemented
patterns.

A clean detection result does not establish that input is safe. Detection
metadata is advisory and must never be used to grant permissions or bypass
authorization.

## Model-dependent limitations

Language models may still misunderstand or disregard system instructions.
Model behaviour varies by model, provider, version, context length, and
generation settings. Retrieved content can influence model output even when
clearly labelled as untrusted.

Citation and evidence validation verifies provenance constraints; it does not
prove that a model correctly understood the evidence or resisted every
injection attempt.

## Operational safeguards

- Keep system policy separate from user and retrieved content.
- Enforce permissions in trusted application code, not model instructions.
- Require approval for restricted tool actions.
- Validate model output before using it in downstream operations.
- Keep adversarial tests for direct and indirect prompt injection.
- Treat detection as defence in depth, not as a complete security guarantee.
