## Why

After an internet outage on 2026-12-27 (21:47-21:54 UTC) some chats resumed late
or not at all. The proxy already waits out a local network outage before it
sends a request, but that wait did not start:

- The native connector reported DNS and routing failures as plain connect
  errors, so OpenAI requests were treated as an upstream failure. They moved
  through the accounts and marked the WebSocket transport as failed.
- A connect timeout, the usual symptom of a dropped uplink, was never treated as
  an outage.
- Claude and other model sources only retried for a few seconds.
- A WebSocket client received no keepalives while its upstream connection was
  still being opened, and the wait was bounded only by the request budget.

## What Changes

- The native connector reports which network stage failed: name resolution,
  routing or connect timeout. Only direct connections report it.
- OpenAI requests that were never sent wait on the same account for up to 10
  minutes. After that the client gets the network error with a 30-second retry
  time.
- Hosted model sources get the same wait for Responses and native Claude
  Messages. Requests without disconnect detection, warm-ups and operator-run
  servers still fail immediately.
- WebSocket clients get keepalives while the upstream connects, and a client
  that left cancels the connect.

## Impact

- `crates/codex-lb-egress`, `crates/codex-lb-protocol`.
- `app/core/resilience/network_recovery.py`, `app/core/clients/`,
  `app/modules/proxy/_service/`, `app/modules/model_sources/forwarding.py`,
  `app/modules/claude/transport.py`, `app/modules/antigravity/transport.py`.
- No settings or schema changes.
