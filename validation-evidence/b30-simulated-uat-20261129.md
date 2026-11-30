# B30.5 User-Executed UAT — 29 November 2026

## Execution and review
The user executed the UAT scenarios locally. ChatGPT reviewed the supplied terminal outputs and API responses against the observed expected behaviour. This record does not claim an external witness or that ChatGPT directly operated the user's machine.

## Results
- PASS: API health endpoint returned HTTP 200.
- PASS: Second synthetic reader principal obtained a session.
- PASS: Reader was denied access to the administrative principal-creation operation.
- PASS: Document ingestion returned accepted and indexed.
- PASS: Duplicate ingestion was identified as duplicate.
- PASS: Offline embedding model loaded and produced normalized 384-dimensional vectors.
- SAFE ABSTENTION: Answer generation returned insufficient_evidence after citation validation failed. The grounding control was not weakened.

## Limitations
- The answer-generation scenario did not produce a verified grounded answer.
- The query-validation endpoint requires the service token; reader-token denial was consistent with its authentication boundary.
- This is user-executed UAT with assistant review, not an external independent-witness exercise.

## Outcome
The observed authentication, authorization, ingestion, deduplication, offline embedding, and fail-closed behaviours were reviewed. The limitation above remains recorded for release transparency.
