## ADDED Requirements

### Requirement: A model offered to no pooled account is refused permanently

When the registry reports a requested model as suppressed and no account can be selected for it, the proxy MUST answer 404 with code `model_not_found`, type `invalid_request_error` and param `model`. A stream whose status was already sent MUST carry the same error in its terminal event. This MUST take precedence over owner-unavailable and opportunistic-traffic errors. Other failures to find an account for a model MUST keep their retryable status and code.

#### Scenario: Old thread compacts with a withdrawn model

- **GIVEN** every pooled account's catalog omits `gpt-5.4`
- **WHEN** a client sends a compaction turn for `gpt-5.4` over WebSocket
- **THEN** it receives an error with status 404 and code `model_not_found`

#### Scenario: Anchored turn uses a withdrawn model

- **GIVEN** a turn whose `previous_response_id` binds it to one account
- **AND** no pooled account is offered its model
- **WHEN** the turn is sent over WebSocket
- **THEN** it receives `model_not_found` and not `previous_response_owner_unavailable`

#### Scenario: Plan does not include the model

- **GIVEN** the registry still lists the model for another plan
- **WHEN** no pooled account has that plan
- **THEN** the request fails with 503 `no_plan_support_for_model`

### Requirement: Withdrawn-model refusals stay local

A refusal for a model offered to no pooled account MUST NOT change account health or trigger failover. Its request log MUST record the local code `model_not_offered` and no upstream status.

#### Scenario: Refusal is logged

- **WHEN** a turn is refused because no pooled account is offered its model
- **THEN** the request log records `model_not_offered` with no account and no upstream status
