## ADDED Requirements

### Requirement: Retry-circuit suppression at submit is a local pre-dispatch refusal

When the HTTP bridge refuses a turn at submit entry because the retry circuit of its key is cooling down, the proxy MUST record that refusal as a local pre-dispatch refusal. The raised error MUST keep its 503 status, its `upstream_request_timeout` code, its message, its `Retry-After` value and its replay-eligibility markers, and the turn MUST NOT be enqueued or sent upstream. Delivery to native clients follows the existing local refusal rule.

#### Scenario: A cooling-down key refuses a native Codex turn

- **GIVEN** the retry circuit of a hard-affinity bridge key is cooling down
- **WHEN** a native Codex client submits a turn that is not replayed on another transport
- **THEN** the client receives the 503 `upstream_request_timeout` error with `Retry-After`
- **AND** no upstream frame is sent for the turn
