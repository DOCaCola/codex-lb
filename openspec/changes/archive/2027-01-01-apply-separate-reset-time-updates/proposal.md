## Why

On December 31 the provider first announced a reset for "tomorrow" and later gave its time, 5 pm PST. NextReset filed the post with the time as an event of its own, without an announcement. codex-lb skipped that event, so the dashboard kept an estimate that was seven hours too late.

## What Changes

- A NextReset event that only updates a time is applied to the reset announced by the post its announcement group names, including when that post is a later post of an announcement codex-lb already follows.
- If no entry has that post yet and the reset is pending, the update opens the entry. The announcement then joins it.
- An update whose event names no announcing post is still skipped.

## Impact

- Specs: `quota-reset-announcements`
- Code: `app/modules/quota_reset_announcements/feed_providers.py`, `app/modules/quota_reset_announcements/feed_engine.py`. No schema change.
