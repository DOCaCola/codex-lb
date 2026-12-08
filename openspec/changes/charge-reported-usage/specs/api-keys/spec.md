## ADDED Requirements

### Requirement: Reported upstream usage is charged whatever the outcome

When a request's upstream reports usage, settlement SHALL finalize the API
key's reservation with that usage, whether the client received a success, a
failure or a cancellation. A reservation SHALL be released only when no usage
was reported and no estimate rule applies.

#### Scenario: Interrupted turn with reported usage
- **WHEN** a client interrupts a turn and the upstream ends it with `response.incomplete` carrying usage
- **THEN** the reservation is finalized with that usage

#### Scenario: Failed response with reported usage
- **WHEN** the upstream ends a response with `response.failed` carrying usage
- **THEN** the reservation is finalized with that usage

#### Scenario: Failure without usage
- **WHEN** a request fails and the upstream reported no usage
- **THEN** the reservation is released
