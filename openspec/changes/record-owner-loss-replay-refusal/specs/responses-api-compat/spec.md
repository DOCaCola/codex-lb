## ADDED Requirements

### Requirement: Owner-loss failures record why the history could not move
When a turn fails closed on owner loss, the system SHALL record `failure_detail` as `<reason>; replay_refusal=<rule>`.
`<rule>` SHALL name the first account-neutrality rule failed by the body another account would have received, by field
names, item types and roles only, or `none` when that body was account-neutral.

#### Scenario: Anchored turn without a verified full history
- **WHEN** a WebSocket turn carrying `previous_response_id` fails closed because its owner is unavailable and no verified
  full-history replacement is held
- **THEN** the request log records `failure_detail` `owner_account_unavailable; replay_refusal=previous_response_id`

#### Scenario: Full history blocked by an account-scoped item
- **WHEN** a turn fails closed because its owner's quota is spent and the held full history contains a
  `configuration_update` item
- **THEN** the request log records `failure_detail` `owner_quota_exhausted; replay_refusal=input_type:configuration_update`

#### Scenario: Reason never contains request content
- **WHEN** the refused body contains message text or metadata values
- **THEN** `failure_detail` contains none of that text or those values
