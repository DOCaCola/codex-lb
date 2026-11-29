## Why

When a turn's owning account is lost (quota spent, paused, or unreachable) and the turn cannot move to another
account, codex-lb fails it closed with `previous_response_owner_unavailable`. A turn can move only when its full history
is account-neutral, and that check has many rules. The request log recorded only that the owner was lost, never which
rule kept the history in place, so the 61 such failures of the last 14 days cannot be attributed to a cause without
reconstructing each client's history.

## What Changes

- The account-neutrality check reports the first rule a request fails, named by field names, item types and roles only.
- A turn that fails closed on owner loss records `<reason>; replay_refusal=<rule>` as its request-log `failure_detail`,
  on the WebSocket connect, WebSocket stream and HTTP stream paths. `none` means the history could have moved.
- The judged body is the one another account would have received: the held full-history replacement when one is
  verified, otherwise the client's request.
- Routing decisions are unchanged.

## Impact

- Spec: `responses-api-compat`.
- Code: `app/modules/proxy/replay_safety.py`, `app/modules/proxy/_service/support.py`,
  `app/modules/proxy/_service/websocket/helpers.py`, `app/modules/proxy/_service/websocket/mixin.py`,
  `app/modules/proxy/_service/streaming/retry.py`.
