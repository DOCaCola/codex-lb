## Why

The direct WebSocket holds the accepted lifecycle frames of an output-free
turn (`response.created`, `response.in_progress`, `response.queued`,
`response.metadata`) for up to 40 seconds, so an overload refusal or an abrupt
close can still be replayed on another account. The replay kept those held
frames as the lifecycle the client would read, suppressed the replay's own
`response.created` and `response.in_progress`, and rewrote the replay's later
frames to the first response id.

That only works when the replay's first forwarded frame carries a higher
`sequence_number` than the last held one. The ChatGPT backend sends
`response.metadata` as its third frame. The first attempt's metadata frame
(sequence 2) is held, and the replay's metadata frame arrives under the same
sequence 2 and is not suppressed. The proxy then refused the replay and
failed the turn as `stream_incomplete` with "Replayed upstream websocket
sequence did not advance". Production recorded 112 such failures since
2026-10-26, and every staged replay on 2026-12-18 ended this way.

The client has read none of the held frames. Keeping them forces the proxy to
stitch two upstream generations into one lifecycle for no benefit.
CLIProxyAPI and opencodex both drop their buffered opening frames when they
fail a refused attempt over.

## What Changes

- When a replay is staged for a direct WebSocket request whose prelude is
  still held, the held frames are discarded.
- The replay's frames reach the client unchanged, under the replay's response
  id and its own `sequence_number` values. No id is rewritten and no frame of
  the replay is suppressed or held.
- The request is still recorded as an accepted-lifecycle replay, so it is
  re-sent exactly once and the failing account is excluded as before.
- Replays of a request whose prelude already reached the client keep the
  existing behaviour: the HTTP bridge, unsequenced direct WebSocket frames,
  and the created-only `generate: false` prewarm.

## Capabilities

### Modified Capabilities

- `responses-api-compat`: the direct WebSocket pre-output hold, the numeric
  sequence rule for replays, and the single-lifecycle accepted replay.

## Impact

An accepted turn that is refused for capacity or loses its transport inside
the hold now completes on the replacement account. The client sees one
response lifecycle, which is the replay's.

- A turn whose replay also fails before its `response.created` ends with a
  single terminal failure and no `response.created`, like any request that
  was never accepted.
- A follow-up turn anchors to the replay's response id, which upstream issued
  on the current connection, so it stays an anchored delta.
- No setting and no schema change.
