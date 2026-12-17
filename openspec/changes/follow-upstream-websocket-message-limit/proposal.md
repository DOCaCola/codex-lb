## Why

A turn whose serialized `response.create` exceeds 15 MiB leaves the upstream
WebSocket and is sent over HTTP. HTTP cannot continue a `store=false` response,
so every later turn of that conversation uploads its full history again. A
Codex Desktop thread with about 110 MB of embedded images did exactly that and
waited 35 to 60 seconds per turn.

The 15 MiB figure is our own constant. The Codex backend announces the message
size it accepts in the `x-codex-websocket-max-message-bytes` handshake header,
and the Codex client follows that header. sub2api reports 128 MiB for it.

## What Changes

- Record the message limit each account's upstream Responses WebSocket
  announces at its handshake and use it as that account's `response.create`
  WebSocket budget. The 15 MiB constant remains the budget while no limit is
  known.
- Send large WebSocket messages the way the Codex client does. The native
  worker writes a message above 1 MiB as 1 MiB frames and keeps reading the
  connection during the upload. Its tungstenite forks move to the revisions
  Codex pins, which removes a quadratic copy on partial writes.
- Scale the wait for the native send acknowledgement with the payload size.
- Fragment large sends on the Python `websockets` transport as well.

## Capabilities

### Modified Capabilities

- `responses-api-compat`: the upstream WebSocket create budget follows the
  account's announced limit.
- `outbound-http-clients`: large WebSocket messages are sent as bounded frames
  with concurrent reads, behind a new native capability.

## Impact

A conversation whose history exceeds 15 MiB stays on, or returns to, the
upstream WebSocket once its account has announced a limit that admits it. No
setting, migration or API change. The native worker and the Python adapter
must be deployed together because of the new required capability.
