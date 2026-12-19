## Why

A stateless provider (Claude, Antigravity, an OpenAI API key) and the native
HTTP fallback continue a conversation from history the proxy retained for the
previous response. That history expired after one hour. A conversation resumed
after a longer pause failed with ``previous_response_not_found``, which the Codex
client shows as an error. On 2026-12-18 all four such errors were Claude
conversations resumed after 1 h 56 min to 3 h 17 min.

Raising the period alone does not hold under the existing budgets. Every turn
stores the whole conversation so far, so a busy session writes about 400 MB an
hour, and the 1 GiB budget would evict the last record of a paused
conversation after roughly 2.5 hours. Nearly all of that volume is records a
later turn has already replaced.

OpenCodex keeps its response state for 24 hours (``RESPONSE_TTL_MS``).

## What Changes

- Continuation history is retained for 24 hours after its turn completed.
  Reads still do not renew it.
- When a turn that continued from a retained response completes and is itself
  retained, the older response is superseded. It stays available for one more
  hour, so a retry of that turn can still continue from it, and it is the
  first entry evicted when a budget is exceeded. An incomplete or interrupted
  turn supersedes nothing, because a client may discard it and continue from
  the older response.
- Native HTTP fallback and model sources build the shared store in one place,
  so both prune the directory with the same retention.
- The entry and byte budgets are unchanged. The checkpoint stores keep their
  own retention.

## Capabilities

### Modified Capabilities

- ``responses-api-compat``: bounded private continuation storage.

## Impact

A conversation on a stateless provider can be resumed up to a day after its
last turn. Disk use stays close to today's: one hour of superseded records
plus the latest record of each conversation of the last day.

- A client that resends complete history every turn names no previous
  response, so its records are not superseded and each is kept for the full
  day, within the budgets.
- Conversation content stays on disk for up to 24 hours instead of one.
- No setting and no schema change.
