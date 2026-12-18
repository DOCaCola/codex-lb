## Context

`2026-12-18-follow-upstream-websocket-message-limit` recorded the limit each
account's upstream announces and retained it on the account row. It decided
that an account with no recorded limit keeps the 15 MiB budget and is not
dialed for a larger frame. This change replaces that decision.

## Decisions

### The limit is treated as a property of the backend

Every account that records a limit dials the one configured Codex backend.
`connect_responses_websocket` has a single caller, which never overrides the
base URL. The two production accounts that have announced so far both
reported 268435456 bytes.

This is likely and unproven. Both accounts are on the Pro plan, and sub2api's
code and tests mention 134217728 and 100663296, so the value has differed
over time or by deployment. The design therefore keeps the per-account
record as the first choice and uses the shared value only where an account
has none.

### An account without a limit uses the largest recorded one

A limit read before the dial only decides whether a socket is opened. The
handshake of that socket then selects the transport and records the
account's own limit.

- A shared limit that is too high costs one handshake. The frame goes over
  HTTP and the account now has its own record.
- A shared limit that is too low sends the frame over HTTP without a dial,
  and the account learns nothing from it.

The largest recorded limit can only err on the side that corrects itself.
It also needs no ordering between handshakes, so it reads the same on every
replica and after a restart from the retained column alone. Using the most
recent announcement was considered. It needs a timestamp per account, and
with accounts that announce different values it would change with whichever
account dialed last.

The shared limit is computed on read from the recorded limits. It is not
stored on the account that borrows it.

### With no recorded limit the socket is dialed

While no account has a recorded limit, nothing is known about the backend,
and the proxy dials whatever the frame size. The dialed socket carries
frames up to its announced limit, or up to the default budget when it
announced none, as before.

This is what the Codex client does on every connection. The earlier design
rejected it because a turn that then goes over HTTP pays a handshake first
whenever the header is absent. That cost remains, limited to an upstream
that announces nothing: a connection that opens with a frame above 15 MiB
completes one handshake, sends that turn over HTTP, and keeps the socket for
its smaller turns. Against the Codex backend the first handshake of any
account ends the state.

The proxy does not remember that a handshake announced nothing. A NULL
column cannot tell that apart from an account that never dialed, so the
memory would be per process and would need its own reconciliation with
other replicas, for an upstream production does not use.

### A handshake without a limit still discards the record

The account then has no recorded limit and follows the two rules above.
While another account still has one, a connection of the first account that
opens with a frame under that limit dials, and its socket carries the
default budget. Each account's next handshake corrects its own record.

### The service-level predictions follow the same rule

`_response_create_frame_requires_http` predicts whether the transport will
send a frame over HTTP. Without a connection it reads the same dial limit.
When none is known it answers no, because the socket will be dialed. A
connected transport answers with the limit of the socket it holds, as
before.

`ResponsesTransport.max_frame_bytes()` returns `None` only for a connection
that holds no socket while no limit is known. Such a connection was created
without a dial because its first frame exceeded the limit known then, and
every record has been discarded since. Its next frame dials.

For that connection the anchor prediction answers no before the dial. If the
dialed socket then carries less than the frame, the turn goes over HTTP with
its anchor, as it already does when a recorded limit proves higher than the
dialed socket's. Both need the upstream to lower or drop its announcement
while a connection without a socket is open.

## Scope and caveats

- Streaming HTTP requests that open one socket per request keep the default
  budget and neither record nor use announced limits.
- No reference shares the limit across accounts. sub2api keeps it per
  account with a 15 MiB budget until known, opencodex and the Codex client
  read it per connection, and the others use a fixed limit.
- No request was sent to OpenAI. Tests use local sockets only.
