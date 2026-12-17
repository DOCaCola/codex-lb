## 1. Implementation

- [x] 1.1 Add the per-account registry of announced WebSocket message limits and record every successful upstream Responses handshake.
- [x] 1.2 Read the budget per send in `ResponsesTransport` and in the two service-level transport predictions.
- [x] 1.3 Fragment large messages in the native worker, relay inbound frames during the upload, and move the tungstenite forks to the Codex revisions.
- [x] 1.4 Add and require the `websocket_fragmented_send_v1` capability.
- [x] 1.5 Scale the native send acknowledgement wait with the payload size.
- [x] 1.6 Fragment large sends on the Python `websockets` transport.

## 2. Validation

- [x] 2.1 Worker protocol tests: bounded fragments with and without compression, inbound relay during a blocked send. The three new tests fail against the previous send path.
- [x] 2.2 Registry unit tests: header parsing, account scoping, expiry, clearing on a handshake without a limit.
- [x] 2.3 Transport tests: a frame between the default and the announced limit stays on WebSocket, a frame above it uses HTTP, a first turn within a known limit opens the WebSocket, a handshake without a limit restores the default.
- [x] 2.4 Service tests: an anchored frame within the announced limit keeps its anchor, and history rebuilt after HTTP turns returns to the WebSocket.
- [x] 2.5 Ruff, format, type check, cargo fmt, clippy and tests, strict OpenSpec validation.

## 3. Review follow-up

- [x] 3.1 A connected socket keeps the limit its own handshake announced. A lazy dial decides the route again once the dialed socket's limit is known.
- [x] 3.2 Retain recorded limits in the data directory across restarts and drop the 24 hour expiry.
- [x] 3.3 Record the limit a socket actually carries. Cap the whole-frame aiohttp transport at the default budget and read its handshake headers.
- [x] 3.4 Bound header parsing by digit count and treat a repeated header as absent on the `websockets` transport.
- [x] 3.5 Start the HTTP bridge owner-side deadline when the send returns.
- [x] 3.6 Cancel the request in the helper when a socket with an unacknowledged command is closed.
- [x] 3.7 Read inbound frames before each fragment, keep the liveness timers running during an upload, and yield between fragments.
- [x] 3.8 Announce the listener's message limit in the downstream Responses WebSocket handshake.
- [x] 3.9 Tests for each item above: transport, registry, client, native adapter, HTTP bridge, worker protocol and handshake announcement.
