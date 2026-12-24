## ADDED Requirements

### Requirement: Start 5h window action

The Providers page of a Codex or Claude account SHALL show a **Start 5h window** action beside Refresh only while the
account can be used and its 5h countdown is not running. The action SHALL report success or failure and SHALL refresh
the displayed quota.

#### Scenario: Countdown is not running
- **WHEN** an active account below its limits reports an idle 5h window
- **THEN** its page shows the action

#### Scenario: Countdown is running or the account is unavailable
- **WHEN** the 5h countdown is running, or the account is paused, needs sign-in or has reached a limit
- **THEN** its page does not show the action
