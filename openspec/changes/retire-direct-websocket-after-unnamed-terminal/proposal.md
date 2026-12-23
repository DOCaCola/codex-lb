# Change: retire-direct-websocket-after-unnamed-terminal

## Why

On the direct Responses WebSocket, an `error` without a response id ends the request it is matched to. Unless the error counts against account health, the upstream socket stays in use. If upstream then still answers that request, `response.created` carries no request id and goes to the next request of the client: it receives a complete answer to an earlier question, recorded as success. After `response.created`, leftover output reaches the client ahead of its next answer.

This is the direct-WebSocket form of the bridge problem fixed in `correlate-bridge-replies-by-send-order`. It stays within one client connection. A client that drops its connection after an error, as Codex does, is not affected.

## What Changes

- A request ended by an event that does not name its response retires the upstream socket. This is decided before the create gate is released, so the client's next request opens a new socket. Turns already sent finish first.
- The rule does not apply to an error that is final: an `invalid_request_error` before `response.created` with a code other than `invalid_response`, or the failure of an HTTP-carried turn that is the only turn in flight. `previous_response_not_found` and missing tool output keep their existing handling.
- A sent request that exceeds its time budget also retires the socket, because its reply can still arrive.
- Upstream events are matched only to requests that were sent. A queued request does not hold a retired socket open; it moves to the next one.

No new setting and no schema change.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `responses-api-compat`: ADDED requirements "Direct WebSocket replies reach only requests that were sent", "Direct WebSocket sockets that may still owe a reply are not reused" and "Direct WebSocket sockets stay usable after a final refusal".

## Impact

- Code: `app/modules/proxy/_service/websocket/mixin.py`; the input-refusal check moves from the bridge to `websocket/helpers.py` and is shared.
- Behaviour: after such an error the next request on the client connection reconnects upstream. The client sees no extra error.
- Operators: no action.
