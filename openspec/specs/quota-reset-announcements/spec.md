# Quota reset announcements

## Purpose

Let an operator record a reset that OpenAI announced for every Codex account, so
that projections plan around it, the dashboard shows it, and the surprise resets
it causes are attributed to it.

## Requirements

### Requirement: Operator-entered reset announcement

The service SHALL let an operator record one open announcement of a reset of the weekly and 5h limits of every Codex account. An announcement MUST hold one estimated time, an optional comment of at most 120 characters and an optional `http` or `https` link. Saving while an announcement is open MUST edit it. A new or changed time MUST be in the future.

#### Scenario: Announce a reset

- **WHEN** an operator saves a future time, a comment and a link while no announcement is open
- **THEN** one open announcement with these values exists

#### Scenario: Time in the past

- **WHEN** an operator saves a new or changed time that is not in the future
- **THEN** the request is rejected with `announced_reset_time_passed` and nothing changes

#### Scenario: Annotate a passed announcement

- **WHEN** an operator saves an open announcement with its unchanged, already passed time and a new comment
- **THEN** the comment is saved

### Requirement: Announcement access and side effects

Reading announcements MUST require account read access. Saving and removing MUST require operations write access and MUST be audited. Recording, editing or removing an announcement MUST NOT change routing and MUST NOT send a webhook event.

#### Scenario: Reader cannot announce

- **WHEN** a user without operations write access saves or removes an announcement
- **THEN** the request is rejected

### Requirement: Attribution of observed resets

The service SHALL attribute a quota reset of a Codex account to the open announcement when the reset is classified as unexpected and is observed from 6 hours before to 24 hours after the announced time. Attribution MUST be recorded once per account and window with the observation time, and MUST NOT depend on a configured webhook destination.

#### Scenario: Surprise reset inside the tolerance

- **WHEN** an account's weekly usage drops before its scheduled deadline two hours after the announced time
- **THEN** the reset is recorded for that account and window on the announcement

#### Scenario: Reset outside the tolerance

- **WHEN** a surprise reset is observed seven hours before the announced time
- **THEN** nothing is attributed

### Requirement: Only surprise resets are attributed

Scheduled resets and resets from a redeemed reset credit MUST NOT be attributed to an announcement, even inside its tolerance. An account whose own reset falls inside the tolerance MUST keep waiting for the announced reset.

#### Scenario: Own scheduled reset inside the tolerance

- **WHEN** an account's weekly window reaches its scheduled reset one hour after the announced time
- **THEN** nothing is attributed and the account still counts as waiting

#### Scenario: Redeemed reset inside the tolerance

- **WHEN** an operator redeems a reset credit on an account one hour after the announced time
- **THEN** nothing is attributed and the account still counts as waiting

### Requirement: Announcement states

The service SHALL report each announcement as `upcoming` while its time is ahead and no account has reset, `rolling` once at least one observable Codex account has reset, `overdue` after its time has passed without an observed reset, and `closed` afterwards. An account MUST count as reset once any of its windows has an attributed reset. Accounts whose usage is not refreshed MUST NOT count as waiting.

#### Scenario: Rollout in progress

- **WHEN** one of three observable accounts has an attributed reset
- **THEN** the announcement is `rolling` with one of three accounts reset

#### Scenario: Time passed without a reset

- **WHEN** the announced time has passed and no reset has been attributed
- **THEN** the announcement is `overdue`

### Requirement: Closing an announcement

An announcement MUST close when every observable Codex account has reset, when the tolerance ends, or when an operator removes it. Removing an announcement with attributed resets MUST keep it and its observations as closed history. Removing one without attributed resets MUST delete it.

#### Scenario: All accounts reset

- **WHEN** every observable Codex account has an attributed reset
- **THEN** the announcement is `closed`

#### Scenario: Remove after observations

- **WHEN** an operator removes an announcement that has attributed resets
- **THEN** it is `closed` and its observations remain

### Requirement: Projection with an announced reset

While an announced time is ahead, the weekly pace SHALL treat it as the reset of every Codex account that has not reset for the announcement and whose own reset comes later: the balance expires, the linear plan ends and the next week starts at the announced time. Accounts that have reset for the announcement, and every account once the time has passed, MUST be projected from their own data.

#### Scenario: Announced reset before an account's own reset

- **WHEN** an account's weekly window resets in three days and a reset is announced in one day
- **THEN** the pace plans that account's balance, plan and next week around the announced time

#### Scenario: Account already reset

- **WHEN** an account has an attributed reset for the open announcement
- **THEN** the pace uses that account's own new weekly window

#### Scenario: Announced time passed

- **WHEN** the announced time has passed and an account has not reset
- **THEN** the pace uses that account's own reset

### Requirement: Announced reset in the weekly pace response

The weekly pace MUST report the announced reset as one event with its time, the credits it returns and, when a recent burn rate is known, the credits that burn leaves unused before it. The accounts waiting for it MUST NOT also be listed with their own reset events.

#### Scenario: One event for the waiting accounts

- **WHEN** two accounts wait for an announced reset that is ahead
- **THEN** the pace reports one announced reset with their combined returned credits and no reset events of their own

### Requirement: Announced reset in "Coming up"

The dashboard SHALL offer the announcement entry in the "Coming up" header to users with operations write access, with the time entered in browser local time. "Coming up" MUST show the open announcement as one row for all Codex accounts with its comment and link. While the time is ahead the row MUST replace the later return and refill rows of the accounts waiting for it. The row MUST stay listed after its time has passed until the announcement closes.

#### Scenario: Upcoming announcement

- **WHEN** a reset is announced within the "Coming up" horizon
- **THEN** one estimated row for all Codex accounts shows its comment, link, returned credits and share of the pool

#### Scenario: Rollout in progress

- **WHEN** resets have been attributed to the open announcement
- **THEN** the row shows how many accounts have reset and the first observed time

#### Scenario: Time passed without a reset

- **WHEN** the announced time has passed and no reset has been attributed
- **THEN** the row stays listed and says the reset has not been observed yet

### Requirement: Announced reset on account cards and charts

An account card MUST mark a limit that waits for the announced reset and count down to the announced time, as an estimate, while that time is ahead. Once it has passed, the weekly limit MUST stay marked and show the account's own countdown. The weekly pace runway MUST mark the announced reset and name it as the next relief when no account's own reset returns quota before it. The account quota chart MUST mark an attributed reset at its observed time, with the comment and link.

#### Scenario: Waiting account card

- **WHEN** an account's weekly limit resets later than an announced reset that is ahead
- **THEN** the card marks the weekly limit and counts down to the announced time as an estimate

#### Scenario: Observed reset on the quota chart

- **WHEN** an account's quota chart covers the time an announced reset was observed on it
- **THEN** the chart marks that time and shows the comment and link below
