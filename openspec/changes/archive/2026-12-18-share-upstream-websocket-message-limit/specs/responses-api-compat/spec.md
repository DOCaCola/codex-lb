## ADDED Requirements

### Requirement: Accounts without a recorded WebSocket message limit share the largest recorded one

Before a socket exists, the dial limit that decides whether an account's upstream WebSocket is dialed MUST be the account's recorded message limit. An account without one MUST use the largest limit recorded for any account. While no account has a recorded limit, the socket MUST be dialed whatever the frame size. The default create budget MUST NOT take part in this decision, and a shared limit MUST NOT be stored as the account's own.

#### Scenario: Account without a limit dials under another account's limit

- **GIVEN** one account has a recorded message limit above the default create budget and another has none
- **WHEN** a first create frame of the account without one exceeds the default budget and does not exceed that limit
- **THEN** the proxy opens the upstream WebSocket for it
- **AND** the dialed socket's own limit selects the transport

#### Scenario: Frame above every recorded limit uses HTTP without a dial

- **GIVEN** one account has a recorded message limit and another has none
- **WHEN** a first create frame of the account without one exceeds that limit
- **THEN** the proxy sends that turn over upstream HTTP
- **AND** no upstream WebSocket is opened for it

#### Scenario: Largest recorded limit is the shared one

- **GIVEN** several accounts have recorded different message limits
- **WHEN** the dial limit of an account without a recorded limit is read
- **THEN** it equals the largest of the recorded limits

#### Scenario: Own limit outranks a larger shared one

- **GIVEN** an account has a recorded message limit and another account has recorded a larger one
- **WHEN** a first create frame of the first account exceeds its own limit and fits the larger one
- **THEN** the proxy sends that turn over upstream HTTP

#### Scenario: Shared limit is replaced by the account's own handshake

- **GIVEN** an account without a recorded limit dialed a socket under another account's limit
- **WHEN** that socket announces a lower limit and the frame exceeds it
- **THEN** the proxy sends that turn over upstream HTTP
- **AND** the account's recorded limit is the one its socket announced
- **AND** the other account's recorded limit is unchanged

#### Scenario: First turn with no recorded limit dials the socket

- **GIVEN** no account has a recorded message limit
- **WHEN** a first create frame exceeds the default create budget
- **THEN** the proxy opens the upstream WebSocket
- **AND** it sends the frame on that socket when the handshake announced a limit that admits it

#### Scenario: Dialed socket announces no limit

- **GIVEN** no account has a recorded message limit
- **WHEN** the socket dialed for a first create frame above the default budget announces no limit
- **THEN** the proxy sends that turn over upstream HTTP
- **AND** later frames on the connection are measured against the default create budget

## MODIFIED Requirements

### Requirement: Upstream WebSocket create budget follows the announced message limit

For turns carried by a downstream WebSocket or an HTTP bridge session, an upstream WebSocket MUST carry response.create frames up to the limit its own handshake announced in `x-codex-websocket-max-message-bytes`, or up to the default create budget when it announced none. The limit MUST apply to the exact frame without a margin. Before a socket exists, the account's dial limit MUST decide whether one is dialed, and the dialed socket's limit MUST then select the transport.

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

- **GIVEN** an upstream WebSocket whose handshake announced no valid limit
- **WHEN** a create frame exceeds the default create budget
- **THEN** the proxy sends that turn over upstream HTTP

#### Scenario: Per-request HTTP streaming keeps the default budget

- **WHEN** a streaming HTTP request resolves its upstream transport for that request alone
- **THEN** the default create budget applies regardless of any recorded limit
- **AND** its handshake does not change the account's recorded limit

### Requirement: Announced WebSocket message limits are recorded per account

Every successful handshake of a persistent upstream Responses WebSocket MUST replace the account's recorded message limit with the limit it announced, and a handshake without a valid limit MUST discard it. A valid limit is a positive decimal integer of at most 1 GiB. The recorded limit MUST be kept on the account's row, MUST NOT be changed by another account's handshake, and MUST be logged when it is first recorded and when it changes.

#### Scenario: Handshake records the limit

- **WHEN** an account's upstream handshake carries `x-codex-websocket-max-message-bytes: 134217728`
- **THEN** the account's recorded limit is 134217728 bytes
- **AND** a later first turn of that account up to that size dials the WebSocket

#### Scenario: Handshake without a limit restores the default budget

- **GIVEN** an account with a recorded message limit above the default create budget
- **WHEN** a later successful handshake of that account carries no valid limit
- **THEN** that socket carries create frames only up to the default budget
- **AND** the account has no recorded limit
- **AND** its next dial decision is that of an account without a recorded limit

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

- **GIVEN** two accounts with recorded message limits
- **WHEN** a handshake of one account announces a different limit
- **THEN** the other account's recorded limit is unchanged
- **AND** each account's dial decision uses its own recorded limit

### Requirement: Anchor withdrawal follows the connected socket

When the proxy decides whether an anchored create frame will leave the upstream WebSocket for HTTP, and a connection for the turn exists, it MUST compare the frame with the limit that connection sends under. The account's dial limit MUST decide only while the connection holds no socket. While no dial limit is known, the frame MUST NOT be treated as leaving the WebSocket.

#### Scenario: Another socket of the account announced a higher limit

- **GIVEN** a connected upstream WebSocket that announced a message limit
- **AND** a later handshake of the same account recorded a higher limit
- **WHEN** an anchored create frame exceeds the connected socket's limit and fits the recorded one
- **THEN** the proxy withdraws the anchor before sending the turn over HTTP

#### Scenario: No dial limit is known

- **GIVEN** no account has a recorded message limit and no socket is connected for the turn
- **WHEN** the proxy decides whether an anchored create frame will leave the WebSocket
- **THEN** it keeps the anchor
