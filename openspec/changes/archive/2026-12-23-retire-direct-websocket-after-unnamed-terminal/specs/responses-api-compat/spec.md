## ADDED Requirements

### Requirement: Direct WebSocket replies reach only requests that were sent

On a direct Responses WebSocket, the proxy MUST match upstream events only to requests it has sent on that upstream socket. A request not yet sent MUST NOT keep a retired socket open and MUST move to a new one.

#### Scenario: A queued request does not receive a late reply

- **GIVEN** request B is registered but not sent
- **WHEN** upstream sends `response.created` or an error without a response id
- **THEN** B is not matched to that event

#### Scenario: A queued request leaves a retired socket

- **GIVEN** a retired socket and request B registered but not sent
- **WHEN** the last request sent on that socket ends
- **THEN** the proxy closes the socket and sends B on a new one

### Requirement: Direct WebSocket sockets that may still owe a reply are not reused

When a sent request ends by an event that does not name its response, or exceeds its time budget, the proxy MUST rule its upstream socket out before it admits the next send. Requests already sent MUST be allowed to finish. The client MUST NOT see an additional error, and the replacement MUST NOT count as a replay.

#### Scenario: Error without a response id is followed by the late reply

- **GIVEN** a client sent request A on its WebSocket connection
- **WHEN** upstream sends an `error` without a response id, before or after `response.created` for A
- **AND** the client sends request B on the same connection
- **THEN** B is sent on a new upstream socket and receives its own answer
- **AND** no late output of A reaches the client

#### Scenario: An expired request retires its socket

- **GIVEN** request A was sent and exceeds its time budget
- **WHEN** the proxy ends A
- **THEN** the client's next request is sent on a new upstream socket

#### Scenario: A request expires before it was sent

- **GIVEN** request A exceeds its time budget while it waits to be sent
- **WHEN** the proxy ends A
- **THEN** the client's next request is sent on the same upstream socket

### Requirement: Direct WebSocket sockets stay usable after a final refusal

An `invalid_request_error` before `response.created` with a code other than `invalid_response` is final and MUST NOT by itself retire the socket. The same applies to a failed turn carried over HTTP while no other turn is in flight. For `previous_response_not_found` and missing tool output, the requirements that handle them decide whether to reconnect.

#### Scenario: Refused input keeps the socket

- **GIVEN** request A was sent and upstream has not created its response
- **WHEN** upstream sends an `invalid_request_error` with code `invalid_image`
- **THEN** the client's next request is sent on the same upstream socket

#### Scenario: An HTTP turn fails beside a socket turn

- **GIVEN** one turn streams over HTTP and another was sent on the socket
- **WHEN** the HTTP exchange fails without naming a response
- **THEN** no further request is sent on that socket
