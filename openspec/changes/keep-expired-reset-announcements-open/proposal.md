## Why

NextReset marks an announced reset as expired one hour after its deadline. codex-lb then closed the announcement at once, although announced times are estimates and a reset still counts towards an announcement for 24 hours. On 2026-12-25 the entry disappeared from the dashboard while every account was still waiting.

## What Changes

- A tracker's expiry no longer closes an announcement. It stays overdue, and late resets are attributed to it, until its matching window ends.
- An announcement without a time closes 24 hours after a tracker reported its expiry, or after 7 days if that is earlier.
- The entry dialog keeps showing the expiry as that tracker's report.

## Impact

- Specs: `quota-reset-announcements`
- Code: `app/modules/quota_reset_announcements`. No schema change.
