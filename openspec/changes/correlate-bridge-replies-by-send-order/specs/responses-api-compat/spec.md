## ADDED Requirements

### Requirement: HTTP bridge replies reach only the request they answer

On an HTTP bridge session, the proxy MUST assign `response.created` only to the request it recorded as sent last on that upstream socket, never to another pending request. It MUST NOT send a `response.create` on a socket while another request sent there has not had its response named. A terminal event for a response already created on the socket MUST NOT be given to a request still waiting for its own.

#### Scenario: Error without a response id is followed by the late reply

- **GIVEN** request A was sent and request B waits for the response-create gate on the same bridge session
- **WHEN** upstream sends an `error` without a response id and then `response.created` for A
- **THEN** B is not sent on that socket and fails with a retryable 502
- **AND** B never receives A's response

#### Scenario: Upstream names a response nobody waits for

- **GIVEN** request A is streaming, and request B was sent and dropped before its response was named
- **WHEN** upstream sends `response.created` for B's response
- **THEN** the proxy closes the socket and ends A with `stream_incomplete`
- **AND** none of B's output reaches A

#### Scenario: Late completion of a request that is gone

- **GIVEN** request A's response was created and A is no longer pending, and request B was sent and is not named yet
- **WHEN** upstream sends `response.completed` with A's response id
- **THEN** B receives nothing and stays pending

### Requirement: HTTP bridge sockets with an unanswered request are not reused

When a request leaves pending ownership before upstream sent a terminal event naming its response, the proxy MUST NOT send further requests on that socket. Submitters waiting for it MUST receive a retryable pre-dispatch error.

#### Scenario: A reconnect clears the fence

- **GIVEN** a socket that refuses further sends
- **WHEN** the session reconnects
- **THEN** requests are sent on the new socket

### Requirement: HTTP bridge sockets stay usable after a final refusal

An error that identifies the refused request by its input (`previous_response_not_found`, missing tool output, or an `invalid_request_error` before `response.created` with a code other than `invalid_response`) is final and MUST NOT retire the socket. An `invalid_request_error` without a code does not identify the refused request and MUST retire the socket. A terminal event on a turn the session carried over HTTP ends that turn's stream, so it is final and MUST NOT retire the socket.

#### Scenario: An oversized turn fails over HTTP

- **GIVEN** request A exceeds the socket message limit and is sent over HTTP
- **WHEN** its HTTP stream fails before `response.created`
- **THEN** A fails and request B is sent on the same session

### Requirement: HTTP bridge output without a response id follows creation order

On an HTTP bridge socket, a `response.*` output frame without a response id MUST be delivered only to the request whose response was created last, or to the request just sent when no response is in progress. A turn the session carries over HTTP can stream at the same time as one on the socket, so creation order MUST be tracked separately for each transport. When that request no longer waits, the frame MUST be dropped. This replaces the multiple-created fallback rules for HTTP bridge sockets.

#### Scenario: Several created responses on one socket

- **GIVEN** requests A and B both have created responses, B's created last, and request C is waiting
- **WHEN** an output frame without a response id arrives
- **THEN** only B receives it

#### Scenario: An HTTP turn and a socket turn stream together

- **GIVEN** request A streams over HTTP and request B, created later, streams on the socket
- **WHEN** output frames without a response id arrive from both
- **THEN** A receives only the HTTP frames and B only the socket frames

#### Scenario: Output before the response is named

- **GIVEN** request A completed on the socket and request B was sent on it
- **WHEN** an output frame without a response id arrives before B's `response.created`
- **THEN** B receives it
