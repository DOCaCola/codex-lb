## MODIFIED Requirements

### Requirement: Closing an announcement

An announcement MUST close when every observable Codex account has reset, when its matching window ends, or when an operator removes it. A tracker's report that an announcement expired MUST NOT close it: an announcement with a time stays open until its matching window ends, and the window of an unconfirmed announcement without a time MUST end 24 hours after the reported expiry if that is earlier than its regular end. Removing an announcement with attributed resets or tracker reports MUST keep it as closed history. Removing one with neither MUST delete it.

#### Scenario: All accounts reset

- **WHEN** every observable Codex account has an attributed reset
- **THEN** the announcement is `closed`

#### Scenario: Remove after observations

- **WHEN** an operator removes an announcement that has attributed resets
- **THEN** it is `closed` and its resets remain attributed

#### Scenario: Lapsed announcement

- **WHEN** a tracker reports an announcement as expired two hours after its time and no account has reset
- **THEN** the announcement stays `overdue`
- **AND** a surprise reset observed before its matching window ends is attributed to it

#### Scenario: Expired announcement without a time

- **WHEN** 24 hours have passed since a tracker reported an unconfirmed announcement without a time as expired
- **THEN** the announcement is `closed`
