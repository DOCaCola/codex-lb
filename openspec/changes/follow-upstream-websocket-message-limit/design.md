## Decisions

### A socket follows its own handshake

A connected upstream WebSocket carries frames up to the limit its own
handshake announced, or the default budget when it announced none.
`ResponsesTransport` reads that ceiling once, when it adopts the socket, and
keeps it for the life of the socket.

### The limit is remembered per account for the dial decision

For a first turn no socket exists yet, so the limit cannot be read from the
connection that will carry the frame. A process-wide registry keeps the limit
of the socket each account opened most recently. Every handshake of a
persistent socket replaces the entry and a handshake without a valid header
removes it. Values that are not positive decimal integers, exceed 1 GiB, or
have more digits than 1 GiB has are treated as absent. This is the approach
sub2api uses.

The recorded value only decides whether a socket is dialed. After the dial the
transport compares the frame with the new socket's ceiling and sends it over
HTTP when it does not fit. A recorded value that is no longer true therefore
costs one handshake and is replaced by that handshake.

### Recorded limits are retained in the data directory

The registry is written to `upstream-websocket-limits.json` whenever an
account's value changes and is loaded at startup. There is no expiry: the
value is a property of the upstream service, changes rarely, and corrects
itself at the next handshake as described above. A file was chosen over a
database table because the content is a small cache that needs no migration,
the same way the Codex version cache is kept. With several replicas each
writes its own view, and the last writer wins.

### The recorded limit is what the socket carries

The aiohttp transport used for routed connections without the native helper
writes each message as one frame. A socket on that transport is capped at the
default budget whatever the upstream announces, and the capped value is what
the registry records, so the dial decision and the socket agree for every
transport.

The `websockets` transport treats a header the peer sent more than once as
absent. The native and aiohttp transports expose one of the values.

### The announced limit is applied without a margin

The proxy measures the exact UTF-8 frame that crosses the socket, after every
metadata injection. Codex and opencodex compare the same quantity against the
announced value with a strict greater-than, so a frame of exactly the limit
stays on WebSocket.

### An unknown limit keeps the 15 MiB budget

Without a recorded limit a first frame above 15 MiB is sent over HTTP and no
WebSocket is opened for it, as before. Dialing only to learn the limit was
considered and dropped: it would add a handshake to a turn that then goes over
HTTP anyway whenever the header is absent.

Consequence: an account whose only traffic is frames above 15 MiB never
learns its limit. Any smaller turn on the account, from any conversation,
teaches it.

### Scope is the persistent upstream WebSocket path

The limit applies wherever `ResponsesTransport` carries the turn: downstream
WebSocket sessions and HTTP bridge sessions. Both service-level checks that
predict the transport choice (anchor withdrawal before an HTTP send, and the
pre-dial oversized test) read the same registry, so they agree with the
transport.

Streaming HTTP requests that resolve a transport per request keep the 15 MiB
budget. That path sizes its in-flight ledger from the fixed budget and opens
one socket per request, so a larger budget there needs its own change.

### The worker uploads like the Codex client

Before this change the worker handed tungstenite one frame of the whole
message and did not read until it was flushed. A 100 MiB frame held pongs and
early server events unread for the whole upload, and the pinned tungstenite
revision copied the remaining buffer on every partial write.

The Codex client writes messages above 1 MiB as 1 MiB frames and keeps reading
between writes. The worker now does the same:

- `message_frames` splits a text or binary message above 1 MiB into
  continuation frames built with `Frame::message_fragment`, so
  permessage-deflate treats them as one message.
- `write_frame` drives ready, send and flush for one frame and yields any
  inbound frame that arrives first. Inbound data is relayed in order, pings are
  answered by the write in progress, and any inbound frame counts as liveness.
- The acknowledgement is emitted after the last frame is flushed. A peer close
  during the upload ends the connection without an acknowledgement.
- Up to 32 inbound frames are read before each fragment, and the task yields
  to the runtime between fragments. Without the yield an upload whose writes
  never block kept the task running, the socket was never polled for
  readability, and a peer close was only seen after the whole upload.
- The ping schedule and the pong deadline keep running during an upload. A due
  ping is written ahead of the next fragment and its pong deadline starts when
  the ping comes due.
- The 1 MiB bound is on message bytes before compression. An incompressible
  fragment grows on the wire by the framing deflate adds to stored data.

The capability `websocket_fragmented_send_v1` is required by the adapter, so a
stale worker fails closed at negotiation.

### The acknowledgement wait grows with the payload

The adapter waited a fixed 30 seconds for `websocket_sent`. It now waits 30
seconds plus one second per MiB of payload, which admits a 128 MiB message at
about 1 MiB per second. The 2-second command dispatch timeout is unchanged: it
covers the write into the worker pipe, is shared with HTTP bodies of the same
size, and production shows no dispatch timeouts with 100 MB bodies.

### An abandoned send is cancelled in the worker

The worker runs one command per socket at a time. When the adapter stops
waiting for an acknowledgement, a close command would queue behind the upload
that is still running. `close()` therefore cancels the socket's request in the
worker when a command is unacknowledged, which drops the connection.

### The bridge deadline for `response.created` starts when the send returns

The HTTP bridge retires a session whose owner sees no `response.created`
within 60 seconds. The clock used to start before the send, so a frame that
took longer than that to upload was retired while it was still being sent. It
now starts when the send has handed the whole frame to the transport.

### The proxy announces its own limit downstream

The Codex client reads `x-codex-websocket-max-message-bytes` from the
handshake and sends a larger request over HTTP without uploading it first.
Without the header it uploads the request, receives close 1009 and then falls
back to HTTP, so the announcement saves one wasted upload. The value is the
listener's `ws_max_size`, which the WebSocket protocol class places in the
connection scope. Under a server that states no limit the header is absent.

## Scope and caveats

- The service decides whether to keep a `previous_response_id` before the
  transport picks a route, and it predicts from the account's recorded limit.
  The two differ only when another socket of the same account opens with a
  different limit while an older socket is still in use. An anchored frame
  between the two limits then goes over HTTP with its anchor and the upstream
  rejects that one turn. Closing this needs the service to ask the transport,
  which changes the `UpstreamWebSocket` protocol.
- Streaming HTTP requests that open one socket per request neither record nor
  use announced limits.
- `MAX_SSE_EVENT_BYTES` (16 MiB) bounds received events and is unchanged.
- The Python `websockets` transport fragments by characters, so a fragment of
  non-ASCII text can exceed 1 MiB on the wire. Neither it nor the aiohttp
  transport is used when the native worker is installed.
- The real announced value is only known from production handshakes. The
  change logs it per account when it is first seen and when it changes.
- No request was sent to OpenAI to verify acceptance of fragmented messages
  beyond what the Codex client already does. Tests use local servers only.
