## MODIFIED Requirements

### Requirement: Shared transports authorize every new turn

Each new logical HTTP bridge turn, synthetic bridge prewarm, and `response.create` on an existing proxy WebSocket MUST re-evaluate the pinned account's policy before dispatch, including when a bridge keeps or reacquires its stream lease. The final check MUST run after the waits for serialized dispatch, durable continuity preparation, and, on a WebSocket, response-create lease acquisition. A WebSocket MUST also check before lease acquisition so that concurrency exhaustion cannot hide a policy denial. Authorization reads MUST NOT hold the bridge pending-response lock, and each read MUST have a five-second deadline.

A blocking policy MUST reject only the unsent work with `account_usage_limit_reached` and release its queue, waiter, lease, reservation, and gate accounting. Already-dispatched work MUST keep its ownership and settlement. A bridge MUST retire after its admitted turns drain. A WebSocket MUST keep its shared upstream for a turn bound to the blocked account and while another response streams on it; an unsent turn that can move MUST instead leave that upstream and reselect an account. A failed or timed-out read MUST reject the new work with HTTP 503 `account_usage_limit_authorization_failed` without retiring the transport, and its request log MUST NOT record an upstream status code.

A missing, paused, or deactivated owner, or a `reauth_required` owner whose stored access token is known to be expired, MUST fail the new turn as owner-unavailable (`previous_response_owner_unavailable` on a WebSocket, the bridge continuity-lost response on a bridge) without creating a new lease. A `reauth_required` owner whose token is not known to be expired MUST be evaluated like an active owner. After the final check, a pending upstream reconnect MUST transfer the unsent frame through the existing reconnect path. The sender MUST atomically confirm that it still owns an unexpired pending frame before binding its owner or sending it; it MUST NOT dispatch or settle again a frame the reader already finalized, and MUST release any lease acquired for that frame. A rejected frame MUST keep ownership of its cleanup until settlement completes, and cancellation MUST propagate without abandoning that cleanup.

#### Scenario: Reused bridge owner reaches its limit

- **GIVEN** an HTTP bridge is pinned to an account from an earlier turn
- **AND** the account's policy becomes `reached` or `data_unavailable`
- **WHEN** a new turn reuses the bridge with a retained or released stream lease
- **THEN** the turn fails with `account_usage_limit_reached` before upstream dispatch
- **AND** earlier turns settle normally and the bridge retires after they drain

#### Scenario: Policy changes while a bridge turn waits for dispatch

- **GIVEN** a bridge turn passed queue and response-create admission
- **WHEN** its account becomes usage-limited during the serialized-dispatch wait or durable continuity preparation
- **THEN** the turn fails with `account_usage_limit_reached` without being sent
- **AND** its queue, waiter, and lease accounting are released

#### Scenario: WebSocket policy read fails

- **GIVEN** a proxy WebSocket has an admitted response in flight
- **WHEN** the policy read for a new `response.create` fails or times out
- **THEN** only the new frame fails with `account_usage_limit_authorization_failed` and is not sent
- **AND** the admitted response completes on the same upstream

#### Scenario: Pinned owner becomes unavailable

- **GIVEN** a proxy WebSocket is pinned to an account that is then deleted, paused, deactivated, or `reauth_required` with a known-expired token
- **WHEN** the client sends a new `response.create`
- **THEN** it fails with `previous_response_owner_unavailable` before upstream dispatch
- **AND** admitted work on the socket continues

#### Scenario: Reauthentication warning keeps policy routing

- **GIVEN** a pinned owner becomes `reauth_required` with a token that is not known to be expired
- **WHEN** a new bridge turn or `response.create` is authorized
- **THEN** an `available` policy permits the same owner and a `reached` policy blocks the turn

#### Scenario: Cancellation interrupts rejected-frame cleanup

- **WHEN** a final check rejects an admitted WebSocket frame and cancellation arrives while its account lease is being released
- **THEN** nothing is sent upstream and the frame's lease, reservation, and gate are released
- **AND** overlapping dispatched work keeps its own settlement

### Requirement: Pinned WebSocket denial and expired-frame ownership

When required-owner selection or the dispatch check returns a local usage-limit denial, the WebSocket MUST NOT select a sibling for that turn. On the Codex-native `/backend-api/codex/responses` route, a turn bound to the owner only by the client's own `previous_response_id` MUST fail with `previous_response_not_found` and a message naming the usage limit, so the client resends its full history and ordinary selection serves it. Continuity telemetry MUST record reason `owner_usage_limited`. Every other turn MUST receive the usage-limit denial. The WebSocket MUST publish finalization ownership for an expired pending frame before cancellation can strand the removed frame.

#### Scenario: Pinned WebSocket owner reaches its reserve

- **WHEN** a previous-response WebSocket request on a public route requires an owner whose reserve blocks admission
- **THEN** it receives the local usage-limit denial and no sibling receives the request

#### Scenario: Codex chat leaves an owner at its reserve

- **GIVEN** a Codex-native WebSocket chat whose account reaches its reserve between two turns
- **WHEN** the client sends the next turn anchored to its previous response
- **THEN** it receives `previous_response_not_found` naming the usage limit and nothing is sent upstream
- **AND** its full-history resend on the same connection runs on another account

#### Scenario: No other account can serve the chat

- **WHEN** that resend finds no selectable account
- **THEN** it fails with `account_usage_limit_reached`

#### Scenario: Cancellation during expired-frame handoff

- **WHEN** the WebSocket removes an expired pending frame
- **AND** the caller is cancelled as ownership transfers
- **THEN** a registered finalization task remains responsible for its settlement
