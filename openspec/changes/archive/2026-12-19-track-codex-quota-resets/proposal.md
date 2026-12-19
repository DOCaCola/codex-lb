## Why

Announced Codex resets were entered by hand, after reading the announcing post,
and needed a time. Many announcements name none ("by end of day"), so they
could not be entered at all, and a reset that followed stayed an unexplained
surprise. Nothing listed the resets an account had received or why. A redeemed
reset credit was sometimes reported as a surprise reset, because the usage
endpoint took a sample or two to show it. Outside webhook delivery, redemptions
were not recorded at all.

## What Changes

- Every detected reset is kept as history with its kind: scheduled, surprise,
  redeemed or announced. The account page lists it, and the quota chart marks
  each reset in the colour of its kind.
- A redemption claims the first drop of each window that follows it, including
  one that shows a few minutes late, and is recorded whether or not a webhook
  destination exists.
- An announcement may have no time. It then counts surprise resets from the
  moment it was posted and does not move any projection.
- A provider confirmation is its own state and keeps the announcement open for
  the accounts that reset late.
- Three public trackers of the announcing posts create and update entries:
  TokenUsage (first sighting), Codex Reset (deadline and text) and NextReset
  (scheduled, confirmed and lapsed). Each can be switched off in the settings.
- What the operator saves or removes wins over the trackers.
- Several announcements can be open at once. Accounts wait for the oldest.

## Capabilities

### Modified Capabilities

- `quota-reset-announcements`: optional time, confirmation, tracker feeds,
  reset history and its presentation.
- `quota-reset-webhook`: durable reset history, redeemed classification and a
  nullable announced time in the announcement reference.

## Impact

New tables `quota_reset_events`, `quota_reset_announcement_sources` and
`quota_reset_feeds`. `quota_reset_events` replaces
`quota_reset_announcement_observations`, whose rows are not carried over: they
lack the usage before and after a reset. New dashboard API `/api/quota-reset-events` and
`/api/settings/quota-reset-feeds`. `resetsAt` of an announcement and
`announcement.expected_at` of a webhook payload can be null. A background
task on the leader replica reads the three trackers over HTTPS, at most once
a minute each, with an identifying User-Agent. Routing does not change.

