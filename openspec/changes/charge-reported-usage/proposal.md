## Why

API-key limits are meant to track what a key's requests cost. Settlement only
charged a reservation when the request succeeded: an interrupted, incomplete
or failed response released it, although the upstream had billed the usage it
reported. In the 30 days to 2026-12-08, 4,504 interrupted native turns
reported 1.03 billion input tokens ($394), and Claude failures and
disconnects another $23, none of it counted against key limits.

## What Changes

- Usage the upstream reported is charged to the key's reservation whatever
  the outcome: success, error or cancellation, on native streams, WebSocket
  turns and model-source dispatches.
- Without reported usage nothing changes: failures release, and the existing
  estimate rules for successes and post-content cancels stay.
- The model-source dispatch's special case for completed answers relayed as
  failures is removed; the general rule covers it.

## Impact

- Affected specs: `api-keys`, `model-source-routing`.
- Request-log rows and costs are unchanged; only the key's limit accounting
  changes.
