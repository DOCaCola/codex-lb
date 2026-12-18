## MODIFIED Requirements

### Requirement: Upstream Responses event size budget
The service SHALL allow upstream Responses SSE events and upstream websocket message frames up to 16 MiB before treating them as oversized. The budget is a fixed application constant (`MAX_SSE_EVENT_BYTES` in `app/core/clients/proxy.py`); it MUST NOT be operator-configurable, and the default serialized upstream `response.create` budget (15 MiB) MUST be derived from it.

#### Scenario: built-in tool output exceeds the old 2 MiB limit
- **WHEN** upstream Responses traffic includes a single SSE event or websocket message frame larger than 2 MiB but not larger than 16 MiB
- **THEN** the proxy continues processing the event instead of closing the upstream websocket locally with `1009 message too big`

#### Scenario: The event budget is not an environment setting
- **WHEN** the process starts with `CODEX_LB_MAX_SSE_EVENT_BYTES` or `CODEX_LB_UPSTREAM_RESPONSE_CREATE_MAX_BYTES` set
- **THEN** the values are ignored, startup logs the removed-setting warning once, and the 16 MiB event budget and the 15 MiB default create budget apply

## ADDED Requirements

### Requirement: Upstream WebSocket create budget follows the announced message limit

For turns carried by a downstream WebSocket or an HTTP bridge session, an upstream WebSocket MUST carry response.create frames up to the limit its own handshake announced in `x-codex-websocket-max-message-bytes`, or up to the default create budget when it announced none. The limit MUST apply to the exact frame without a margin. Before a socket exists, the account's recorded limit MUST decide whether one is dialed, and the dialed socket's limit MUST then select the transport.

#### Scenario: Frame between the default budget and the announced limit stays on WebSocket

- **GIVEN** an upstream WebSocket whose handshake announced a message limit above the default create budget
- **WHEN** a create frame exceeds the default budget and does not exceed the announced limit
- **THEN** the proxy sends the frame over that WebSocket
- **AND** an anchored frame keeps its previous_response_id

#### Scenario: Frame of exactly the announced size stays on WebSocket

- **WHEN** a create frame is exactly as large as the limit the socket announced
- **THEN** the proxy sends it over the upstream WebSocket

#### Scenario: Frame above the announced limit uses HTTP

- **GIVEN** an upstream WebSocket whose handshake announced a message limit
- **WHEN** a create frame exceeds that limit and fits the HTTP body budget
- **THEN** the proxy sends that turn over upstream HTTP

#### Scenario: First turn within a recorded limit opens the WebSocket

- **GIVEN** an earlier handshake of the account recorded a message limit above the default create budget
- **WHEN** a new downstream connection's first create frame exceeds the default budget and does not exceed the recorded limit
- **THEN** the proxy opens the upstream WebSocket and sends the frame on it

#### Scenario: Dialed socket announces less than the recorded limit

- **GIVEN** the account's recorded limit admits a first create frame
- **WHEN** the socket dialed for that frame announces a lower limit, or none, and the frame exceeds what that socket carries
- **THEN** the proxy sends that turn over upstream HTTP
- **AND** later frames on the connection are measured against the dialed socket's limit

#### Scenario: Connected socket keeps its own limit

- **GIVEN** a connected upstream WebSocket that announced a message limit
- **WHEN** another handshake of the same account records a different limit
- **THEN** frames on the connected socket are still measured against the limit it announced

#### Scenario: History rebuilt after HTTP turns returns to the WebSocket

- **GIVEN** a conversation whose previous turns were sent over HTTP because they exceeded the default create budget
- **AND** the account has since recorded a message limit that admits the conversation's full history
- **WHEN** the next turn arrives
- **THEN** the proxy sends the full history over the upstream WebSocket without a previous_response_id
- **AND** no upstream HTTP request is made for that turn

#### Scenario: Unknown limit keeps the default budget

- **WHEN** a create frame exceeds the default budget for an account with no recorded limit
- **THEN** the proxy sends that turn over upstream HTTP
- **AND** no upstream WebSocket is opened for an initial turn

#### Scenario: Per-request HTTP streaming keeps the default budget

- **WHEN** a streaming HTTP request resolves its upstream transport for that request alone
- **THEN** the default create budget applies regardless of any recorded limit
- **AND** its handshake does not change the account's recorded limit

### Requirement: Announced WebSocket message limits are recorded per account

Every successful handshake of a persistent upstream Responses WebSocket MUST replace the account's recorded message limit with the limit it announced, and a handshake without a valid limit MUST discard it. A valid limit is a positive decimal integer of at most 1 GiB. The recorded limit MUST be kept on the account's row, MUST NOT apply to another account, and MUST be logged when it is first recorded and when it changes.

#### Scenario: Handshake records the limit

- **WHEN** an account's upstream handshake carries `x-codex-websocket-max-message-bytes: 134217728`
- **THEN** the account's recorded limit is 134217728 bytes
- **AND** a later first turn of that account up to that size dials the WebSocket

#### Scenario: Handshake without a limit restores the default budget

- **GIVEN** an account with a recorded message limit above the default create budget
- **WHEN** a later successful handshake of that account carries no valid limit
- **THEN** a first create frame above the default budget uses HTTP again

#### Scenario: Invalid header value is ignored

- **WHEN** the header value is empty, zero, negative, not a decimal integer, above 1 GiB, or longer than a value of 1 GiB can be
- **THEN** no limit is recorded for the account
- **AND** the value does not raise

#### Scenario: Recorded limit survives a restart

- **GIVEN** an account recorded a message limit before the process stopped
- **WHEN** the process starts again and the account's first create frame fits that limit
- **THEN** the proxy dials the upstream WebSocket for it

#### Scenario: Recorded limit reaches the other replicas

- **GIVEN** two replicas that share the database
- **WHEN** a handshake on one replica records a changed limit for an account
- **THEN** the other replica uses that limit for the account's next dial decision once it observes the account routing invalidation

#### Scenario: Failed write is retried

- **GIVEN** a changed limit whose write to the account's row failed
- **WHEN** a later handshake of any account succeeds, including one that announces the same value
- **THEN** the write is attempted again
- **AND** the replica keeps using the changed limit until then

#### Scenario: Limit is removed with its account

- **WHEN** an account with a recorded limit is deleted
- **THEN** no recorded limit remains for it

#### Scenario: Retained value that is no longer true corrects itself

- **GIVEN** a retained limit that is higher than what the upstream now announces
- **WHEN** the socket dialed because of it announces the lower limit
- **THEN** the frame is routed by the dialed socket's limit
- **AND** the lower limit replaces the retained one

#### Scenario: Limit is scoped to its account

- **WHEN** one account has a recorded limit and another has none
- **THEN** the default create budget applies to the account without one

### Requirement: Whole-frame WebSocket transports keep the default create budget

An upstream WebSocket transport that writes each message as a single frame MUST carry create frames only up to the default create budget, whatever limit the upstream announces. The cap MUST apply to that socket alone, and the account's recorded limit MUST remain the value the upstream announced.

#### Scenario: Whole-frame transport ignores a larger announced limit

- **GIVEN** an upstream WebSocket on a transport that cannot split a message into frames
- **WHEN** its handshake announces a limit above the default create budget
- **THEN** a create frame above the default budget uses HTTP
- **AND** the account's recorded limit equals the announced limit

### Requirement: Anchor withdrawal follows the connected socket

When the proxy decides whether an anchored create frame will leave the upstream WebSocket for HTTP, and a connection for the turn exists, it MUST compare the frame with the limit that connection sends under. The account's recorded limit MUST decide only while no connection exists.

#### Scenario: Another socket of the account announced a higher limit

- **GIVEN** a connected upstream WebSocket that announced a message limit
- **AND** a later handshake of the same account recorded a higher limit
- **WHEN** an anchored create frame exceeds the connected socket's limit and fits the recorded one
- **THEN** the proxy withdraws the anchor before sending the turn over HTTP

### Requirement: Downstream Responses WebSocket handshake announces the accepted message size

The proxy MUST state the largest message its listener accepts in the `x-codex-websocket-max-message-bytes` header of every downstream Responses WebSocket handshake it accepts. The value MUST equal the listener's configured WebSocket message limit. Under a server that does not state its limit, the header MUST be absent.

#### Scenario: Accepted handshake carries the listener limit

- **WHEN** a client opens a Responses WebSocket on a listener configured for 256 MiB messages
- **THEN** the handshake response carries `x-codex-websocket-max-message-bytes: 268435456`

#### Scenario: Server without a stated limit

- **WHEN** the application runs under a server that does not publish its WebSocket message limit
- **THEN** the handshake response carries no such header
