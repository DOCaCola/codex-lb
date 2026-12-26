## Why

On 2026-12-25 a second reset for every account was announced 29 seconds after the first account had reset. NextReset filed the post under the first reset's event, and codex-lb followed that grouping. The first entry was complete, so the dashboard and the weekly pace never showed the second reset.

## What Changes

- An announcement a tracker files under an earlier reset gets its own entry when it was posted after the first of our accounts had reset. Later posts of that event belong to the newer entry.
- A post that only changes the time, and any announcement posted before the rollout began, still updates the existing entry.
- When a tracked reset gets a later post, the earlier post keeps the time and text it was reported with.

## Impact

- Specs: `quota-reset-announcements`
- Code: `app/modules/quota_reset_announcements`. No schema change.
