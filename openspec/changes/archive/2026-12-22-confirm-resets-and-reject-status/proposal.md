## Why

Automatic reset redemption checked its setting before waiting for the redeem lock
and reading the available resets. An operator who switched it off during those
steps still lost a reset, which cannot be undone (sub2api b34b484).

A failed response that carries an error code but no error type was answered with
HTTP 502, even when the code says the request itself is invalid. Clients retry a
502, so they resent a request that could only fail again (sub2api e56cc03fe).

## What Changes

- Confirm the setting and the account immediately before an automatic Codex or
  Claude reset is reserved. A stopped attempt leaves no pin or operation behind.
- Answer request-rejection codes with HTTP 400 on Responses, Chat, Messages and
  compaction, whether or not the error carries a type.

## Impact

- Manual resets are unchanged.
- `previous_response_not_found` keeps its masked 502.
