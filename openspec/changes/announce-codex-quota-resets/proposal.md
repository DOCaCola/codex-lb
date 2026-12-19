## Why

OpenAI sometimes announces that every Codex account gets its weekly and 5h
limits reset at a given time, ahead of the accounts' own schedules. codex-lb
only learned of such a reset when it happened and reported it as an
unexplained surprise reset. Until then the dashboard kept counting down to
each account's own reset, so the weekly pace, the runway and "Coming up"
planned for quota that was about to be replaced. Afterwards nothing tied the
observed resets, or their webhook events, to the announcement.

## What Changes

- An operator records one announced reset: an estimated time, a short comment
  and an optional link.
- A surprise reset observed on a Codex account from 6 hours before to 24 hours
  after the announced time is attributed to the announcement, per account and
  window. Scheduled and redeemed resets are never attributed.
- While the announced time is ahead, an account that has not reset yet is
  projected to reset at that time when it comes before its own reset: its
  balance expires then, its weekly plan ends then and its next week starts
  then. After the time passes, projections follow the account's own data.
- The dashboard shows the announcement in "Coming up", on the account cards,
  on the weekly pace runway and, once observed, on the account quota chart.
- `quota.reset` webhook events of attributed resets carry a reference to the
  announcement.
- The announcement closes when every observable Codex account has reset, when
  the tolerance ends or when an operator removes it.

## Capabilities

### New Capabilities

- `quota-reset-announcements`: entry, attribution, lifecycle, projection
  effect and dashboard presentation of an announced Codex reset.

### Modified Capabilities

- `quota-reset-webhook`: reset events reference the announcement they were
  attributed to.

## Impact

New tables `quota_reset_announcements` and
`quota_reset_announcement_observations`, new dashboard API
`/api/quota-reset-announcements`, a new `announcedReset` field on the weekly
pace response and a new `announcement` field on `quota.reset` webhook
payloads. Routing does not change. No webhook event is sent for the
announcement itself.
