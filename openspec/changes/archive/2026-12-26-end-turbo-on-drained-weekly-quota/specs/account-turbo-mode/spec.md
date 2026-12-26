## ADDED Requirements

### Requirement: Turbo mode ends when the weekly quota is used up

The service SHALL end turbo mode on an account when a polled or live usage
reading shows a weekly or longer window fully used, regardless of the auto-off
setting. While the current weekly window is fully used, the service SHALL
reject enabling turbo mode. A fully used shorter window MUST NOT end turbo mode.

#### Scenario: Weekly quota used up with auto-off disabled
- **GIVEN** turbo with auto-off disabled
- **WHEN** a usage reading shows the weekly window at 100% used
- **THEN** turbo mode is ended for that account
- **AND** later requests, including those served from credits, carry no turbo tier

#### Scenario: Enable while the weekly quota is used up
- **GIVEN** the account's current weekly window is at 100% used
- **WHEN** an operator enables turbo
- **THEN** the request is rejected with `weekly_quota_drained`

#### Scenario: Only the 5h window is used up
- **GIVEN** turbo is enabled and the weekly quota has capacity left
- **WHEN** a usage reading shows the 5h window at 100% used
- **THEN** turbo mode stays enabled
