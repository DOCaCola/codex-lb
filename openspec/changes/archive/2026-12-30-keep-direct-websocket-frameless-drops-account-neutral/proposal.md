## Why

When OpenAI's side of a direct Responses WebSocket disappears without a close
frame, the turn's account is charged with a transient failure. The missing
frame says something about the connection, not the account, and the HTTP bridge
already treats it that way. The charge backs a healthy account off and can
strand conversations bound to it. Upstream PR #2883 fixes the same defect.

## What Changes

- A direct WebSocket ending that the adapter reports as a transport end without
  a received close frame no longer writes account error-health.
- The turn still fails as `stream_incomplete`, and replay rules are unchanged.
- Protocol errors and close frames that upstream sent are treated as before.

## Impact

- `app/modules/proxy/_service/websocket/mixin.py`.
- Unlike the HTTP bridge, the direct path has no windowed account-drain signal
  for repeated eventless drops.
