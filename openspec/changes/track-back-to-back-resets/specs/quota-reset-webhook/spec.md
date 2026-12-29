## ADDED Requirements

### Requirement: One reset per quota cycle

When a reset moves a window's deadline, samples that still report the ended deadline, with a tolerance of 60 seconds, MUST NOT change the reset baseline and MUST NOT create an event. A reset that keeps the deadline ends no cycle, so a later drop with the same deadline MUST still be detected.

#### Scenario: Old usage reported again during a rollout

- **WHEN** a window reset from 98% to 0% with a new deadline, then reports 98% with the old deadline and then 0% with the new one
- **THEN** one reset is recorded and one notification is enqueued

#### Scenario: Next reset of the new cycle

- **WHEN** the window later drops from 40% to 0% in the new cycle
- **THEN** a second reset is recorded
