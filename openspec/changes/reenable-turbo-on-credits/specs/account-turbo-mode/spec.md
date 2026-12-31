## MODIFIED Requirements

### Requirement: Turbo mode ends when the weekly quota is used up

The service SHALL end turbo mode on an account when a polled or live usage
reading shows that a weekly or longer window was fully used after turbo was
enabled, regardless of the auto-off setting. A fully used shorter window MUST
NOT end turbo mode.

While the current weekly window is fully used, the service SHALL accept
enabling turbo mode only if the account has credits its credit policy allows it
to spend.

#### Scenario: Weekly quota used up with auto-off disabled
- **GIVEN** turbo with auto-off disabled, enabled while weekly quota was left
- **WHEN** a usage reading shows the weekly window at 100% used
- **THEN** turbo mode is ended for that account
- **AND** later requests, including those served from credits, carry no turbo tier

#### Scenario: Enable on credits
- **GIVEN** the account's current weekly window is at 100% used and it has credits it may spend
- **WHEN** an operator enables turbo
- **THEN** turbo is enabled and requests served from credits carry the turbo tier
- **AND** further readings of that window at 100% used do not end it

#### Scenario: Later weekly window used up
- **GIVEN** turbo was enabled on credits with auto-off disabled and the weekly quota has since reset
- **WHEN** a usage reading shows the new weekly window at 100% used
- **THEN** turbo mode is ended for that account

#### Scenario: Enable while the weekly quota is used up
- **GIVEN** the account's current weekly window is at 100% used
- **AND** its credit balance is empty or its credit policy forbids spending credits
- **WHEN** an operator enables turbo
- **THEN** the request is rejected with `weekly_quota_drained`

#### Scenario: Change options of running turbo without credits left
- **GIVEN** turbo is on, the weekly window is at 100% used and the credits have run out
- **WHEN** an operator changes a turbo option
- **THEN** the change is accepted

#### Scenario: Only the 5h window is used up
- **GIVEN** turbo is enabled and the weekly quota has capacity left
- **WHEN** a usage reading shows the 5h window at 100% used
- **THEN** turbo mode stays enabled
