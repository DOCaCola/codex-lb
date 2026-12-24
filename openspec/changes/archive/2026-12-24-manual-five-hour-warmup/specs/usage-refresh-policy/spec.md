## ADDED Requirements

### Requirement: Operator-requested 5h warm-up

The system SHALL let an operator with account write access send one warm-up request to an active Codex account whose
current usage reading shows a 5h window that has not started counting down. It SHALL use the configured warm-up model
and prompt, and MUST NOT depend on the global or per-account automatic warm-up switches. At most one request SHALL be
sent per usage reading. The attempt SHALL be recorded and logged as warm-up traffic, and a successful one SHALL be
followed by a usage refresh.

#### Scenario: Idle window is started
- **GIVEN** an active account whose current reading shows an idle 5h window
- **AND** automatic warm-up is disabled globally and for the account
- **WHEN** the operator requests a warm-up
- **THEN** one request with the configured model and prompt is sent through that account
- **AND** the account's usage is refreshed

#### Scenario: Countdown is running or unknown
- **WHEN** the 5h countdown is running, the account has no 5h window, or its reading is outdated
- **THEN** the request is refused with a conflict and nothing is sent upstream

#### Scenario: Request is repeated
- **WHEN** a second warm-up is requested for a usage reading that was already used
- **THEN** it is refused with a conflict and nothing is sent upstream

#### Scenario: Upstream rejects the warm-up
- **WHEN** upstream does not complete the warm-up request
- **THEN** the operator receives the upstream error and the failed attempt is logged
