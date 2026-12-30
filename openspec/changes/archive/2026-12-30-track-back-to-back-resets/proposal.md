## Why

On 2026-12-28 and 2026-12-29 OpenAI announced one reset for every account right
after another. The tracking mixed them up:

- A post made within a day of a finished reset joined that reset's entry. Codex
  Reset knew its deadline, but the next reset only got an entry over an hour
  later, after the accounts had already reset.
- NextReset added the following announcement to the finished event and kept the
  old time, so the new entry had a time an hour before its own post. That time
  also overruled the correct deadline from Codex Reset.
- An announced time is a deadline. A reset more than 6 hours before it was not
  attributed, although resets have arrived well ahead of their deadline.
- During a rollout the usage endpoint switches between the new and the old quota
  cycle for several minutes. Each switch back was recorded and sent as another
  surprise reset, and one of them was counted for the next announcement.

## What Changes

- A deadline Codex Reset reports for a post made after every account reset opens
  the next reset's entry, unless a tracker reported that post as a confirmation.
- A NextReset time that had already passed when the post was made is ignored. The
  time of an entry comes from the newest post that names one.
- The matching window of an announcement with a time starts at the announcement,
  or 6 hours before the time when that is earlier.
- A sample that shows the quota cycle an earlier reset cut short is ignored by
  reset detection.

## Impact

- `app/modules/quota_reset_announcements/`, `app/modules/quota_webhook/`.
- No settings, API or schema changes. The ended deadline is stored in the
  existing baseline snapshot.
