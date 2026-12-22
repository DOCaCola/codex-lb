## ADDED Requirements

### Requirement: Synthetic requests carry no codex-lb marker

Requests that codex-lb originates itself on a Codex account (limit warm-ups, cache isolation probes and quota planner
warm-ups) MUST NOT send a header name, header value or request ID that names codex-lb or the internal feature. Their
`x-request-id` SHALL be a plain UUID. Local request logs SHALL still identify these requests.

#### Scenario: Limit warm-up

- **WHEN** a limit warm-up is sent
- **THEN** no upstream header name or value contains `codex-lb`
- **AND** `x-request-id` is a plain UUID

#### Scenario: Quota planner warm-up

- **WHEN** the quota planner sends a warm-up for a decision
- **THEN** the upstream request ID is the decision's UUID
- **AND** the request log keeps the `quota-warmup-` ID used to recognise a completed decision
