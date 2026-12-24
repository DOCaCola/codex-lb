## ADDED Requirements

### Requirement: Operator-requested Claude 5h warm-up

The system SHALL let an operator with write access send one warm-up request to a Claude account whose 5h window was
observed and has no reset time. It SHALL use the configured warm-up prompt with the account's cheapest priced enabled
model and SHALL stay on that account. The reply's quota headers SHALL update the account's windows, and the request
SHALL be logged as warm-up traffic.

#### Scenario: Idle Claude window is started
- **GIVEN** a Claude account whose 5h window was observed without a reset time
- **WHEN** the operator requests a warm-up
- **THEN** one request is sent through that account
- **AND** the returned account shows the reset time from the reply

#### Scenario: Claude countdown is running or unknown
- **WHEN** the 5h window has a reset time or was never observed
- **THEN** the request is refused with a conflict and nothing is sent upstream

#### Scenario: Anthropic rejects the warm-up
- **WHEN** Anthropic does not complete the request
- **THEN** the operator receives the upstream error and the failed request is logged
