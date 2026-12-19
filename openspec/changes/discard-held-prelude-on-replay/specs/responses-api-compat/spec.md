## MODIFIED Requirements

### Requirement: Direct WebSocket holds the accepted prelude while the turn is output-free and replayable

For a direct Responses WebSocket model-generating request -- not a `generate: false` prewarm -- that is the socket's only pending request and still has its single replay and a re-sendable body (no `previous_response_id`, or a retry-safe fresh payload, including a client-anchored delta whose anchored history the proxy recorded), the proxy MUST hold `response.created` and the following `response.in_progress`, `response.queued`, and `response.metadata` frames instead of sending them, for at most 40 seconds from `response.created`, which covers the observed arrival of accepted overload refusals on the ChatGPT backend (0.9 to 36.5 seconds after acceptance). The proxy MUST send the held frames unchanged and in order, before any later frame of that response, when the response produces any other forwarded frame (output, a surfaced terminal, or a lifecycle frame after the deadline), when the hold deadline passes even though upstream stays silent, or when a frame of another request on the same socket arrives. Sent held frames establish the downstream sequence watermark like any other sent frame.

While frames are held, an output-free failure that "Accepted output-free capacity failures are replayed within a single response lifecycle" accepts MUST be replayed, and the held frames MUST be discarded when the replay is staged. The client has read none of them, so it reads only the replay's lifecycle: the replay's frames MUST be forwarded unchanged, under the replay's response id and its own `sequence_number` values, and MUST NOT be held again. A terminal failure the proxy synthesizes for a holding request -- for example a stalled or closed upstream -- MUST send the held frames unchanged before the failure, because they belong to the lifecycle the failure terminates. A failure to persist the capability lineage of the held `response.created` MUST discard the held frames, so the client never observes that response. A keepalive for a request whose prelude is held MUST NOT name its response id. `response.queued` and `response.metadata` MUST NOT count as lifecycle progress and MUST NOT end the accepted output-free window.

#### Scenario: Overload inside the hold is replayed within one lifecycle
- **GIVEN** a direct `/backend-api/codex/responses` WebSocket request whose upstream sends `response.created` (0) and `response.in_progress` (1)
- **WHEN** upstream emits an output-free `server_is_overloaded` `error` within the hold
- **THEN** the proxy re-sends the request once under the accepted-replay rules
- **AND** the client never reads the first attempt's `response.created` or `response.in_progress`
- **AND** the client reads the replay's frames unchanged, under the replay's response id and the replay's own `sequence_number` values

#### Scenario: Abrupt close inside the hold is replayed within one lifecycle
- **WHEN** upstream closes the transport abruptly after a held prelude and before any output
- **THEN** the proxy replays the request once and the client observes a single `response.created` and a `response.completed` carrying that id, both from the replay

#### Scenario: A held metadata frame does not block the replay
- **GIVEN** upstream sends `response.created` (0), `response.in_progress` (1) and `response.metadata` (2), all held
- **WHEN** upstream emits an output-free `server_is_overloaded` `error` within the hold and the replay's upstream sends the same three frames under the same `sequence_number` values
- **THEN** the client receives the replay's three frames followed by its output and `response.completed`
- **AND** the request is not settled as `stream_incomplete`

#### Scenario: Output commits the held prelude
- **WHEN** the first output frame of a holding response arrives
- **THEN** the proxy sends the held frames and then the output frame, and the request can no longer be replayed

#### Scenario: Silence past the deadline commits the held prelude
- **GIVEN** upstream sends `response.created` (0) and `response.in_progress` (1) and then stays silent beyond the hold deadline
- **WHEN** the deadline passes
- **THEN** the proxy sends the held frames without waiting for another upstream frame
- **AND** a capacity terminal that arrives later keeps the sequenced fail-closed contract

#### Scenario: A non-replayable terminal is surfaced after the held prelude
- **WHEN** a quota, rate-limit, or other non-replayable terminal arrives while frames are held
- **THEN** the proxy sends the held frames and then that terminal unchanged

#### Scenario: Another request on the socket ends the hold
- **WHEN** a frame of another request on the same socket arrives while a response's prelude is held
- **THEN** the proxy sends the held frames before that frame, and a request that is not the socket's only pending request does not open a hold

#### Scenario: A synthesized terminal failure sends the held prelude first
- **WHEN** the proxy synthesizes a terminal failure for a holding request, for example because upstream stalls or closes
- **THEN** the client receives the held frames unchanged, followed by the failure

#### Scenario: A lineage persistence failure discards the held prelude
- **WHEN** the capability lineage for a held `response.created` cannot be persisted
- **THEN** the held frames are never sent and the client observes only the failure

#### Scenario: Metadata frames do not end the output-free window
- **WHEN** upstream sends `response.queued` or `response.metadata` between `response.created` and an output-free capacity terminal
- **THEN** those frames are held with the prelude and the accepted replay still applies

### Requirement: Direct WebSocket replay never mixes numeric response sequences

For direct Responses WebSocket requests, the proxy MUST NOT transparently replay a request on a fresh upstream generation after any finite integer `sequence_number` frame for that request has been successfully sent downstream, except for the verified no-generation prewarm case defined below. When an upstream close would otherwise trigger replay, the proxy MUST settle the failed pending request without emitting frames from a new upstream generation under the existing downstream response id, and MUST close the downstream WebSocket with code 1011 so the client can retry on a fresh transport. When an upstream terminal error would otherwise trigger quota, authentication, security-work, or equivalent replay, the proxy MUST finalize and surface that terminal error without reconnecting. Suppressed frames, frames held by the direct WebSocket pre-output hold until they are committed, and non-integer sequence sentinels MUST NOT by themselves disable otherwise-safe replay. A replay of a request whose prelude was still held discards those frames, so the client reads a single upstream generation and the held `sequence_number` values set no watermark for the replay.

The sole numeric-sequence exception MUST require `request_kind = "prewarm"`, a
literal normalized `generate = false`, exactly one recorded
`response.created`, no visible output, sequence watermark `0`, a single pending
request, and the existing one-shot replay eligibility. The proxy MUST suppress
the replayed `response.created` and MUST NOT renumber or synthesize sequences.
If a later replay event has a finite integer sequence that does not advance
beyond the exposed watermark, the proxy MUST settle it as `stream_incomplete`,
emit no synthetic terminal frame, and close downstream with code 1011.

#### Scenario: Sequenced response is interrupted before completion
- **WHEN** a direct WebSocket model-generating request has emitted `response.created` or another frame with a finite integer `sequence_number`
- **AND** upstream closes before a terminal response event
- **THEN** codex-lb does not transparently replay that request under the existing downstream response id
- **AND** no lower replay sequence is emitted downstream
- **AND** the downstream WebSocket closes with code 1011

#### Scenario: Prewarm metadata without generate-false body is not sufficient
- **WHEN** a direct WebSocket request claims `request_kind = "prewarm"`
- **BUT** its normalized body does not contain the literal `generate = false`
- **AND** a numeric sequence has been sent downstream
- **THEN** codex-lb does not transparently replay the request

#### Scenario: Progressed prewarm is not replayed
- **WHEN** a verified no-generation prewarm has emitted `response.created` and
  any additional `response.*` progress event
- **AND** upstream closes before completion
- **THEN** codex-lb does not transparently replay the request
- **AND** the downstream WebSocket closes with code 1011

#### Scenario: Replayed prewarm sequence must advance
- **GIVEN** a verified no-generation prewarm is replayed after exposing
  `response.created` at sequence `0`
- **WHEN** a non-suppressed replay frame has a finite integer
  `sequence_number <= 0`
- **THEN** codex-lb emits no frame from that replay generation downstream
- **AND** it settles the request as `stream_incomplete`
- **AND** it closes the downstream WebSocket with code 1011

#### Scenario: Unsafe replay settles request ownership
- **WHEN** sequenced replay is refused after upstream close or a replay sequence fails to advance
- **THEN** response-create admission, account-local leases, API-key reservations, and request logging are finalized exactly once
- **AND** the failed attempt does not become a successful continuity owner

#### Scenario: Sequenced retryable terminal event is not replayed
- **WHEN** a direct WebSocket request has successfully emitted a finite integer `sequence_number`
- **AND** upstream emits a terminal error that would ordinarily trigger transparent quota, authentication, or security-work replay
- **THEN** codex-lb does not reconnect or resend the request
- **AND** the terminal error is finalized and remains client-visible under the existing error contract

#### Scenario: Sequence-free startup remains replayable
- **WHEN** upstream closes before any numeric sequence-bearing frame has been successfully sent downstream
- **AND** the request otherwise satisfies the existing one-shot replay guard
- **THEN** codex-lb MAY transparently replay the request on a fresh upstream connection

#### Scenario: Suppressed frame does not establish exposure
- **WHEN** codex-lb suppresses an upstream frame before downstream emission
- **AND** the suppressed frame contains a numeric `sequence_number`
- **THEN** that frame does not establish the downstream sequence watermark

#### Scenario: Held frame does not establish exposure until committed
- **WHEN** the pre-output hold keeps `response.created` (0) and `response.in_progress` (1) instead of sending them
- **AND** an output-free capacity terminal or an abrupt close follows within the hold
- **THEN** no numeric sequence has been sent downstream and the accepted output-free replay MAY proceed
- **AND** the held frames are discarded, and the replay's frames are sent downstream with the replay's own `sequence_number` values starting at its `response.created`

### Requirement: Accepted output-free capacity failures are replayed within a single response lifecycle

When a native Codex HTTP bridge or direct WebSocket `response.create` has been accepted upstream — `response.created` and optionally `response.in_progress` were forwarded downstream, or on the direct WebSocket held by the pre-output hold, and no output item, text or tool delta, reasoning prelude, or tool call has been observed — and the turn then fails output-free, the proxy MUST re-send the request exactly once and the client MUST observe a single response lifecycle: exactly one `response.created`, no duplicated `response.in_progress`, and every later frame (including `response.completed` or a second terminal failure) carrying the response id of the `response.created` the client read. That is the first attempt's id when its prelude was forwarded, and the replay's id when the direct WebSocket prelude was still held. The bounded clean-close retry that pre-created requests receive MUST NOT extend an accepted lifecycle to a third send.

An output-free failure is either a terminal `error` / `response.failed` whose normalized code is `server_is_overloaded`, `overloaded_error`, or `model_at_capacity`, or whose message names the selected-model capacity, or, on the direct WebSocket surface, a transport close that is not account-neutral. HTTP bridge transport loss MUST instead follow the zero-event-only requirement below and MUST NOT replay an accepted lifecycle. The terminal MUST NOT name another response and MUST NOT report output items or billed output or reasoning tokens. Quota and rate-limit codes after acceptance MUST keep their stronger classification and MUST NOT be replayed. Anchored continuations without a retry-safe fresh payload, requests sharing the socket with another pending request, and requests whose replay budget is consumed MUST NOT be replayed. The other-pending check MUST be evaluated under the pending lock at the moment the replay is decided, after every await the terminal handling performs, never from a snapshot taken before such an await. The requirement "Direct WebSocket replay never mixes numeric response sequences" still applies: a direct WebSocket request whose prelude carrying a finite integer `sequence_number` was sent downstream -- committed by output, by another request, or by the pre-output hold deadline -- MUST NOT be replayed, and its capacity terminal or transport close keeps the existing fail-closed handling. A prelude still held by the pre-output hold has not been sent and does not prevent the replay.

The replay of a request whose prelude was forwarded MUST capture the client-visible response id and arm prelude suppression before the request's upstream response id is cleared. The replay of a direct WebSocket request whose prelude is still held has no client-visible id: it MUST discard the held frames and forward the replay's frames unchanged. On the HTTP bridge the replay MUST re-claim the session response-create gate without waiting; when another request holds the gate the upstream terminal MUST be forwarded unchanged. The replay MUST re-acquire shared work admission before sending, and when the request body is account-neutral the failing account MUST be excluded from the replacement selection on the HTTP bridge and on a direct WebSocket whose affinity cannot resolve to a hard sticky owner. A replay that swaps a retry-safe fresh body in for an anchored one MUST re-derive its owner requirement from the fresh body (an account-neutral body releases the anchor owner's pin; an account-bound body keeps it), and the failing account MUST NOT be excluded while the replay is still required to reconnect to it. On the direct WebSocket surface the failing account MUST NOT be excluded either when the request's affinity may resolve to a hard `CODEX_SESSION` owner the request state does not carry -- a `CODEX_SESSION` affinity (bare session header or turn state) or any affinity that consults a raw legacy compatibility row (`legacy_selection_key`) -- because a resolved hard row narrows selection to its owner and excluding that owner fails every re-selection with `hard_affinity_saturated`; such a replay reconnects through selection without an exclusion, exactly as the created-only transport-close replay did before this change. When the fresh body cannot release that pin -- the client supplied the anchor, or the fresh body names an account-scoped upload -- the replay MUST go to the account that accepted it and MUST NOT fail the turn closed as `previous_response_owner_unavailable`. On the direct WebSocket the replay reconnects, and upstream resolves a `store=false` anchor only on the connection that produced it, so an anchored request MUST be re-sent as its retry-safe fresh body, never as the anchored body; on the HTTP bridge a capacity terminal re-sends the anchored body to that account. The classified capacity code an accepted terminal is replayed under MUST be a transparent replay code (`model_at_capacity` is reported as `server_is_overloaded`). When the request is API-key-backed, the failing account's health write MUST wait for the request's reservation settlement, as for pre-created replays. On the HTTP bridge transport messages MUST NOT replay an accepted turn.

#### Scenario: Bridge terminal capacity error after acceptance is retried on another account

- **GIVEN** the HTTP responses session bridge is enabled and two accounts are selectable
- **AND** upstream delivers `response.created` and `response.in_progress` for a native Codex request and then an `error` with `code = "server_is_overloaded"` or `code = "model_at_capacity"` and no output
- **WHEN** the bridge processes that terminal
- **THEN** the request is re-sent once on the other account
- **AND** the client observes exactly one `response.created`
- **AND** the `response.completed` the client receives carries that `response.created` id

#### Scenario: Bridge bare overload code after an accepted anchored follow-up is replayed

- **GIVEN** an HTTP bridge follow-up turn whose `previous_response_id` the proxy injected and whose full resend is retained as a retry-safe fresh body
- **AND** upstream accepted it (`response.created` forwarded) and produced no output
- **WHEN** upstream then emits an `error` with code `server_is_overloaded` or `overloaded_error` whose message does not name the selected-model capacity
- **THEN** the bridge stages the single-lifecycle replay and hands the request to the pre-created retry exactly as it does after the selected-model capacity message (owner-switch prep with the fresh body, or the anchored body to its owner)
- **AND** a client-supplied anchor is forwarded unchanged, because the bridge's pre-created retry only re-sends proxy-injected anchors

#### Scenario: Bridge abrupt close after acceptance fails without replay

- **GIVEN** an unanchored native Codex bridge request whose `response.created` and `response.in_progress` were forwarded
- **WHEN** the upstream websocket closes with a non-account-neutral close before any output
- **THEN** the request fails with stream_incomplete and no replacement send occurs

#### Scenario: WebSocket accepted capacity failures are retried within one lifecycle

- **GIVEN** a direct `/backend-api/codex/responses` WebSocket request whose `response.created` and `response.in_progress` were forwarded or are held by the pre-output hold
- **AND** the connection carries no Codex session affinity that may resolve to a hard sticky owner (no `CODEX_SESSION` kind and no raw legacy compatibility lookup)
- **WHEN** upstream then emits an output-free capacity `error` or closes the transport abruptly
- **THEN** the proxy reconnects excluding the failing account and re-sends the request once
- **AND** the client observes exactly one `response.created` and one `response.in_progress` and a `response.completed` carrying that id

#### Scenario: A sequenced direct WebSocket prelude keeps the existing fail-closed contract

- **GIVEN** a direct `/backend-api/codex/responses` WebSocket request whose `response.created` (0) and `response.in_progress` (1) carried finite integer `sequence_number` values and were sent downstream, for example because the pre-output hold reached its deadline while upstream stayed silent
- **WHEN** upstream then emits an output-free capacity `error`
- **THEN** the proxy MUST NOT reconnect or re-send the request and MUST finalize and surface that terminal unchanged
- **WHEN** upstream instead closes the transport abruptly before any output
- **THEN** the proxy MUST record the request as `stream_incomplete` without emitting a synthetic terminal under the visible id and MUST close the downstream WebSocket with code 1011
- **AND** in both cases no replacement account is connected

#### Scenario: Output before the capacity failure disables the replay

- **WHEN** any `response.output_item.added`, text or tool delta, or buffered reasoning prelude was observed before the capacity terminal or transport close
- **THEN** the proxy MUST NOT replay the request and MUST forward the terminal unchanged

#### Scenario: Terminals reporting output are not replayed

- **WHEN** the capacity terminal payload carries a non-empty `output` list, `usage.output_tokens > 0`, or `usage.output_tokens_details.reasoning_tokens > 0`
- **THEN** the proxy MUST NOT replay the request

#### Scenario: Quota and rate-limit codes after acceptance stay fail-closed

- **WHEN** an accepted request fails with `rate_limit_exceeded`, `usage_limit_reached`, `insufficient_quota`, `usage_not_included`, or `quota_exceeded`, even with the selected-model capacity message
- **THEN** the proxy MUST forward the terminal without replaying

#### Scenario: Anchored continuations without a retry-safe fresh payload are not replayed

- **WHEN** the accepted request carries `previous_response_id` and no retry-safe fresh payload is retained
- **THEN** the proxy MUST forward the failure without replaying

#### Scenario: A second capacity failure surfaces one terminal under the visible id

- **WHEN** the replayed request also fails output-free, including a clean upstream close before the replay's `response.created`
- **THEN** the proxy MUST NOT attempt a third send
- **AND** the client observes one terminal failure with no second `response.created` or `response.in_progress`

#### Scenario: An anchored accepted follow-up is replayed with its fresh body on another account

- **GIVEN** a direct WebSocket follow-up turn whose `previous_response_id` the proxy injected and whose full resend is retained as a retry-safe, account-neutral fresh body
- **AND** the connection carries no Codex session affinity that may resolve to a hard sticky owner
- **AND** upstream accepted the turn (`response.created` and `response.in_progress` forwarded) on the anchor's owner
- **WHEN** upstream then emits an output-free capacity `error` with code `server_is_overloaded` or `model_at_capacity`, or closes the transport abruptly
- **THEN** the proxy re-sends the fresh body without `previous_response_id` on another account, excluding the owner
- **AND** the client observes exactly one `response.created` and a `response.completed` carrying that id

#### Scenario: An account-bound accepted replay reconnects to its owner

- **WHEN** an accepted replay's body still requires one account (bound replay owner, uploaded file, anchored owner, or turn-state owner)
- **THEN** the proxy MUST NOT exclude that account and MUST reconnect to it

#### Scenario: A Codex-session accepted replay keeps its hard sticky owner eligible

- **GIVEN** a direct WebSocket connection whose `session_id` (or thread) header selects a `CODEX_SESSION` affinity, so selection consults the raw legacy compatibility row for that key
- **AND** that raw row names one account as the hard owner while the request state carries no owner pin (unanchored, account-neutral turn)
- **AND** upstream accepted the turn on that owner (`response.created` and `response.in_progress` forwarded) and then emitted an output-free capacity `error` or closed the transport abruptly
- **WHEN** the proxy replays the turn
- **THEN** the proxy MUST NOT exclude the owner or request a sticky reallocation, and MUST reconnect through selection so the hard row resolves to the owner again
- **AND** the client observes exactly one `response.created` and a `response.completed` carrying that id, never a connect failure after `hard_affinity_saturated`
- **AND** the owner still receives the capacity health penalty (deferred behind API-key settlement when the request is keyed)
- **AND** a request whose affinity cannot resolve to a hard owner (no `CODEX_SESSION` kind, no raw legacy lookup) is still excluded and moved

#### Scenario: A transport close of a client-anchored accepted turn reconnects to its owner

- **GIVEN** a direct WebSocket accepted turn (`response.created` and `response.in_progress` forwarded) whose `previous_response_id` the client supplied and whose full resend is retained as a retry-safe fresh body
- **WHEN** upstream closes the transport abruptly before any output
- **THEN** the proxy re-sends the fresh body once to the account that accepted it, keeping the owner pin the client's anchor established and without excluding that account
- **AND** the client observes exactly one `response.created` and a `response.completed` carrying that id

#### Scenario: A turn-state session re-sends an accepted replay to its owner

- **GIVEN** a direct WebSocket connection whose `x-codex-turn-state` resolves to an owner account (the native Codex flow: the handshake token of the previous connection is echoed and the proxy injects the completed id as `previous_response_id`, retaining the full resend as a retry-safe fresh body)
- **AND** upstream accepted the follow-up on that owner and then emitted an output-free capacity `error` or closed the transport abruptly
- **WHEN** the proxy replays the turn with the fresh body
- **THEN** the turn-state owner pin survives the fresh-body install (it is a session pin, not a body pin) and the proxy MUST NOT exclude the owner
- **AND** the proxy reconnects to the owner on a fresh socket and re-sends the fresh body once
- **AND** the client observes exactly one `response.created` and a `response.completed` carrying that id, never `previous_response_owner_unavailable`
- **AND** a pre-created owner replay in the same session (capacity code before `response.created`) is likewise re-sent to the owner instead of excluding it

#### Scenario: A capacity terminal of an anchored accepted turn that cannot leave its owner is re-sent to that owner

- **GIVEN** a direct WebSocket accepted turn (`response.created` and `response.in_progress` forwarded) that carries `previous_response_id` and retains a retry-safe fresh body
- **AND** the fresh body cannot release the anchor owner's pin: the client supplied the anchor, or the fresh body names an account-scoped uploaded file
- **WHEN** upstream emits an output-free capacity `error`
- **THEN** the proxy re-sends the fresh body, without `previous_response_id`, once to the account that accepted it, keeping the owner pin and without excluding it
- **AND** the client observes exactly one `response.created` and a `response.completed` carrying that id
- **AND** the proxy MUST NOT rewrite the terminal into `previous_response_owner_unavailable`
- **AND** for an API-key-backed request the owner's health write waits for the reservation settlement

#### Scenario: Accepted replay health writes wait for API-key settlement

- **GIVEN** an API-key-backed accepted request that fails output-free and is replayed
- **WHEN** the replay reaches its terminal
- **THEN** the failing account's health write is applied only after the request's reservation settlement commits

#### Scenario: Another pending request or a busy create gate forwards the original error

- **WHEN** another request is pending on the same upstream socket, or another `response.create` holds the bridge session response-create gate
- **THEN** the proxy MUST forward the upstream terminal unchanged and MUST NOT modify the accepted request's identity

#### Scenario: A younger turn admitted while the accepted terminal is handled forwards the original error

- **GIVEN** a direct WebSocket accepted request (`response.created` and `response.in_progress` forwarded) that released the session response-create gate at `response.created`
- **AND** the sender admits and sends a younger `response.create` on the same upstream socket while the reader awaits the accepted request's thread-affinity refresh for its output-free capacity terminal
- **WHEN** the reader decides whether to replay the accepted request
- **THEN** the other-pending guard MUST observe the younger request
- **AND** the proxy MUST forward the upstream terminal unchanged, MUST NOT modify the accepted request's identity, and MUST NOT retire the shared socket under the younger request

#### Scenario: A transport close while another response shares the bridge socket replays nothing

- **GIVEN** an HTTP bridge upstream socket carrying an accepted, output-free request and a sibling: either a response the client is already reading, or a pre-created `response.create` that has not seen its `response.created` yet and still holds the session response-create gate
- **WHEN** the upstream socket closes abruptly
- **THEN** the proxy MUST NOT reconnect the accepted request alone, and MUST NOT reconnect the pre-created sibling alone either
- **AND** both pending requests fail closed with `stream_incomplete` promptly
- **AND** for the visible-sibling shape this is exactly what happened before accepted replays existed; for the pre-created-sibling shape it replaces the earlier behaviour of retrying the pre-created sibling alone while the accepted request stayed bound to the dead upstream until the stale pending sweep -- the pre-created sibling gives up its lone retry so no request is stranded

#### Scenario: A binary frame does not replay an accepted turn

- **WHEN** the bridge upstream socket yields a protocol-invalid binary frame while an accepted request is pending
- **THEN** the proxy MUST NOT replay the accepted request

