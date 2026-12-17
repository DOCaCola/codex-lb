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
