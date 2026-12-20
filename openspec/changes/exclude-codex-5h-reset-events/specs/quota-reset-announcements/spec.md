## ADDED Requirements

### Requirement: Rollout countdown freshness

The dashboard MUST refresh stale announcement data on return to the tab and during active polling. Only long-window resets MUST contribute to matching, progress and chart history. Waiting cards MUST stop estimating the deadline once rollout begins. The 5h limit MUST retain its individual timer.

#### Scenario: Returning to the dashboard
- **WHEN** a weekly reset occurred in the background
- **THEN** the account's card resumes its own countdown on refresh
- **AND** other accounts still waiting show rollout progress even before the estimated time

## MODIFIED Requirements

### Requirement: Operator-entered reset announcement

The service SHALL let an operator record an announcement of a reset of the weekly limits of every Codex account. An announcement MUST hold an optional estimated time, an optional comment of at most 120 characters and an optional `http` or `https` link. Saving MUST edit the current announcement, the oldest one still open, and create one when none is open. A new or changed time MUST be in the future.

#### Scenario: Announce a reset

- **WHEN** an operator saves a future time, a comment and a link while no announcement is open
- **THEN** one open announcement with these values exists

#### Scenario: Announce without a time

- **WHEN** an operator saves an announcement without a time
- **THEN** one open announcement without a time exists

#### Scenario: Time in the past

- **WHEN** an operator saves a new or changed time that is not in the future
- **THEN** the request is rejected with `announced_reset_time_passed` and nothing changes

#### Scenario: Annotate a passed announcement

- **WHEN** an operator saves an open announcement with its unchanged, already passed time and a new comment
- **THEN** the comment is saved

### Requirement: Attribution of observed resets

The service SHALL match each unexpected long-window reset to the oldest eligible open announcement, once per account and window regardless of webhook configuration. Match from 6 hours before to 24 hours after the estimate. Without an estimate, match from the announcement post through 7 days later. Saving an announcement or learning its time MUST match previously unclaimed resets in that period.

#### Scenario: Surprise reset inside the tolerance

- **WHEN** an account's weekly usage drops before its scheduled deadline two hours after the announced time
- **THEN** the reset is recorded for that account and window on the announcement

#### Scenario: Reset outside the tolerance

- **WHEN** a surprise reset is observed seven hours before the announced time
- **THEN** nothing is attributed

#### Scenario: Announcement without a time

- **WHEN** a surprise reset is observed one hour after an announcement without a time was posted
- **THEN** the reset is attributed to that announcement

#### Scenario: Reset observed before the entry

- **WHEN** an announcement is saved whose window contains an unattributed surprise reset
- **THEN** that reset is attributed to the announcement

### Requirement: Announcement states

The service SHALL report each announcement as `upcoming` while no account has reset and its time is ahead or unknown, `overdue` after its time has passed without a reset or confirmation, `confirmed` once the provider confirmed the rollout and no account has reset, `rolling` once at least one observable Codex account has reset, and `closed` afterwards. An account MUST count as reset once a tracked reset is attributed to it. Accounts whose usage is not refreshed MUST NOT count as waiting.

#### Scenario: Rollout in progress

- **WHEN** one of three observable accounts has an attributed reset
- **THEN** the announcement is `rolling` with one of three accounts reset

#### Scenario: Time passed without a reset

- **WHEN** the announced time has passed and no reset has been attributed
- **THEN** the announcement is `overdue`

#### Scenario: Confirmed before any reset is observed

- **WHEN** a confirmation is reported and no account has reset
- **THEN** the announcement is `confirmed`

### Requirement: Announced reset on account cards and charts

While waiting, the weekly card MUST show the estimated deadline when it precedes the regular reset. Rollout or confirmation MUST replace the estimate with “any moment”. Otherwise the regular countdown applies. The weekly pace runway MUST mark the future estimate and name it as the next relief when it comes first. The quota chart MUST mark an attributed reset at its observed time.

#### Scenario: Waiting account card

- **WHEN** an account's weekly limit resets later than an announced reset that is ahead
- **THEN** the card marks the weekly limit and counts down to the announced time as an estimate

#### Scenario: Rollout reached other accounts

- **WHEN** another account has reset for the announcement and this account has not
- **THEN** the card marks the weekly limit and shows "any moment" in place of a countdown

#### Scenario: Observed reset on the quota chart

- **WHEN** an account's quota chart covers the time an announced reset was observed on it
- **THEN** the chart marks that time in the colour of announced resets, and the reset history shows the comment and link

### Requirement: Reset history on the account page

A Codex account page MUST list each tracked reset with time, limit, kind, usage before and after, and the reason. The chart MUST mark each reset at its observed time with a colour and legend per kind. Both views exclude 5h refills without a filter.

#### Scenario: Weekly and 5h limit reset together

- **WHEN** an announced reset cleared an account's weekly and 5h limits in one snapshot
- **THEN** the history shows one weekly row with the announcement's comment and link

#### Scenario: Routine refills

- **WHEN** an account's 5h limit refilled on schedule
- **THEN** the history and the chart omit that reset
