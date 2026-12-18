## Why

The proxy decides whether to dial an account's upstream WebSocket before a
socket exists, from the message limit that account's last handshake
announced. An account that has not completed a handshake yet has no such
limit and falls back to the 15 MiB default budget. A turn above 15 MiB is
then sent over HTTP without a dial, so the account cannot learn its limit
from that turn.

After the last production restart one account had no retained limit. Its two
oversized threads uploaded their full history over HTTP for seven minutes,
at 43 to 45 seconds per turn, until an unrelated small request dialed a
socket. Both accounts that have announced so far reported the same value,
268435456 bytes, and every account dials the same backend.

The Codex client never has this gap. It dials first and reads the limit from
the handshake of the socket it is about to use.

## What Changes

- An account without a recorded limit uses the largest limit recorded for
  any account when the proxy decides whether to dial.
- While no account has a recorded limit, the proxy dials the socket whatever
  the frame size and lets its handshake select the transport.
- The 15 MiB default budget no longer takes part in the dial decision. It
  remains the budget of a socket whose handshake announced no limit.
- A handshake without a limit still discards the account's recorded limit.
  The account then decides its next dial like any account without one.

## Capabilities

### Modified Capabilities

- `responses-api-compat`: the dial decision of an account without a recorded
  WebSocket message limit.

## Impact

A new, idle or restarted account keeps large conversations on the upstream
WebSocket from its first turn once any account has announced a limit.

- No setting, no schema change and no new header.
- Against an upstream that announces no limit, a connection that opens with a
  frame above 15 MiB now completes one handshake before that turn goes over
  HTTP.
