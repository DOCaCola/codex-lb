## Why

A Codex compaction routed to an OpenRouter model (GLM 5.3 Flash) never reached
the client. The proxy asked the source for a non-streaming summary and sent
nothing until the whole answer arrived. GLM needed 2–7 minutes for 7–22k output
tokens, so Codex's 300 s idle timer expired, it retried twice, and each attempt
completed and was billed upstream while codex-lb recorded it as
`dispatch_interrupted` without cost. A WebSocket source turn is also silent
while the source opens (110 s to first token in the first attempt), because the
model-source relay has no pending keepalive, unlike the native WebSocket path.

opencodex fixed the same failure by streaming routed compaction upstream and
sending typed heartbeats while the summary is pending; Codex ignores SSE
comments and WebSocket pings for its idle timer.

## What Changes

- Source compaction requests stream from the source; the proxy collects the
  completed response and keeps the existing completeness, truncation and
  tool-call checks.
- A streamed compaction answer carries keepalive frames (typed
  `codex.keepalive` for native Codex clients) while the summary is generated,
  then the compaction checkpoint or the relayed failure.
- The compact endpoint collects the same stream into its JSON envelope.
- A client that leaves closes the source stream, so the source stops
  generating, and the request is settled as cancelled.
- Source compaction selects only sources whose model supports streaming.
- The model-source WebSocket relay sends `codex.keepalive` to native Codex
  clients until a source turn yields its stream.

## Capabilities

### Modified Capabilities

- `model-source-routing`: source compaction streams and keeps clients alive;
  WebSocket source turns keep pending native clients alive.

## Impact

`app/modules/model_sources/compaction.py`, `app/modules/proxy/api.py`,
`app/modules/model_sources/websocket.py` and tests. No settings, migration or
client change; the keepalive interval is the existing
`sse_keepalive_interval_seconds`.
