## Decisions

### The limit is remembered per account

The transport for a turn is chosen before its frame reaches a socket, and for
a first turn before any socket exists. The limit therefore cannot be read from
the connection that will carry the frame. A process-wide registry keeps the
value each account announced at its most recent successful handshake. Every
handshake replaces the entry, a handshake without a valid header removes it,
and an entry older than 24 hours is ignored. Values that are not positive
decimal integers, or exceed 1 GiB, are treated as absent. This is the approach
sub2api uses.

The registry is in memory. After a restart an account uses the default budget
until its first handshake.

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

The capability `websocket_fragmented_send_v1` is required by the adapter, so a
stale worker fails closed at negotiation.

### The acknowledgement wait grows with the payload

The adapter waited a fixed 30 seconds for `websocket_sent`. It now waits 30
seconds plus one second per MiB of payload, which admits a 128 MiB message at
about 1 MiB per second. The 2-second command dispatch timeout is unchanged: it
covers the write into the worker pipe, is shared with HTTP bodies of the same
size, and production shows no dispatch timeouts with 100 MB bodies.

## Scope and caveats

- The proxy does not announce a limit of its own to downstream clients.
  sub2api does. Clients keep deciding with their built-in default.
- `MAX_SSE_EVENT_BYTES` (16 MiB) bounds received events and is unchanged.
- The Python `websockets` transport fragments by characters, so a fragment of
  non-ASCII text can exceed 1 MiB on the wire. The aiohttp transport cannot
  fragment and sends one frame. Neither is used when the native worker is
  installed.
- The real announced value is only known from production handshakes. The
  change logs it per account when it is first seen and when it changes.
- No request was sent to OpenAI to verify acceptance of fragmented messages
  beyond what the Codex client already does. Tests use local servers only.
