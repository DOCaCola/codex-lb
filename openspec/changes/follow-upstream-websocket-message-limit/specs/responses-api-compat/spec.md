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

For turns carried by a downstream WebSocket or an HTTP bridge session, the upstream WebSocket budget for a response.create frame MUST be the limit the account's most recent successful upstream Responses WebSocket handshake announced in `x-codex-websocket-max-message-bytes`. The limit MUST apply to the exact frame without a margin. While no limit is recorded for the account, the default create budget MUST apply.

#### Scenario: Frame between the default budget and the announced limit stays on WebSocket

- **GIVEN** the account's upstream WebSocket handshake announced a message limit above the default create budget
- **WHEN** a create frame exceeds the default budget and does not exceed the announced limit
- **THEN** the proxy sends the frame over the upstream WebSocket
- **AND** an anchored frame keeps its previous_response_id

#### Scenario: Frame of exactly the announced size stays on WebSocket

- **WHEN** a create frame is exactly as large as the announced limit
- **THEN** the proxy sends it over the upstream WebSocket

#### Scenario: Frame above the announced limit uses HTTP

- **GIVEN** the account's upstream WebSocket handshake announced a message limit
- **WHEN** a create frame exceeds that limit and fits the HTTP body budget
- **THEN** the proxy sends that turn over upstream HTTP

#### Scenario: First turn within a known limit opens the WebSocket

- **GIVEN** an earlier handshake of the account announced a message limit above the default create budget
- **WHEN** a new downstream connection's first create frame exceeds the default budget and does not exceed the announced limit
- **THEN** the proxy opens the upstream WebSocket and sends the frame on it

#### Scenario: History rebuilt after HTTP turns returns to the WebSocket

- **GIVEN** a conversation whose previous turns were sent over HTTP because they exceeded the default create budget
- **AND** the account has since announced a message limit that admits the conversation's full history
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

### Requirement: Announced WebSocket message limits are recorded per account

Every successful upstream Responses WebSocket handshake MUST replace the account's recorded message limit, and a handshake without a valid limit MUST discard it. A valid limit is a positive decimal integer of at most 1 GiB. A recorded limit MUST NOT be used for more than 24 hours without a fresh handshake, and MUST NOT apply to another account. The service MUST log an account's limit when it is first recorded and when it changes.

#### Scenario: Handshake records the limit

- **WHEN** an account's upstream handshake carries `x-codex-websocket-max-message-bytes: 134217728`
- **THEN** later create frames of that account are measured against 134217728 bytes

#### Scenario: Handshake without a limit restores the default budget

- **GIVEN** an account with a recorded message limit above the default create budget
- **WHEN** a later successful handshake of that account carries no valid limit
- **THEN** a create frame above the default budget uses HTTP again

#### Scenario: Invalid header value is ignored

- **WHEN** the header value is empty, zero, negative, not a decimal integer, or above 1 GiB
- **THEN** no limit is recorded for the account

#### Scenario: Recorded limit expires

- **WHEN** more than 24 hours pass without a handshake of the account
- **THEN** the default create budget applies to that account

#### Scenario: Limit is scoped to its account

- **WHEN** one account has a recorded limit and another has none
- **THEN** the default create budget applies to the account without one
