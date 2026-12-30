## Why

Requests too large for the upstream WebSocket go over HTTP with their complete
history. The older code that replaced historical images and tool outputs with
omission notices has had no caller since then, but its functions, tests and
specification remained and contradict the current behaviour.

## What Changes

- Remove the unused history-slimming functions and their tests.
- Remove the specification of history slimming. Three outdated scenarios are deleted
  directly from the main specification, because a change cannot drop single scenarios.

## Impact

- `app/core/clients/proxy.py` and `app/modules/proxy/_service`.
- No runtime behaviour changes.
