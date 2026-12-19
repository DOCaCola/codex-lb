# responses-api-compat delta

## ADDED Requirements

### Requirement: Policy and routing distinguish effort history from active effort

The proxy SHALL authorize every explicit effort update using the operator name for the requested model. Only models offering Persistent map wire `disabled` to Persistent. Account selection and compaction compatibility SHALL consider the last nonblank update before the baseline. Native history SHALL remain unchanged.

#### Scenario: Switching back to high
- **WHEN** a key allowing high and Persistent replays disabled then high on a Persistent model
- **THEN** both updates pass and the active effort is high

### Requirement: Screenshot transport selection precedes dispatch

The HTTP Responses bridge SHALL send eligible screenshots within the final serialized socket budget. Valid requests over the image admission or upload budget MUST use HTTP before dispatch if portable. WS-only state MUST fail explicitly when no safe transport exists. Ambiguous sends MUST NOT be retried on HTTP.

#### Scenario: New screenshot exceeds the bridge budget
- **WHEN** an unanchored portable request exceeds the bridge budget within the ingress limit
- **THEN** one HTTP send preserves the full history and images

## MODIFIED Requirements

### Requirement: Responses input images bypass the HTTP bridge

The service MUST bypass the HTTP responses bridge for a `/v1/responses`,
`/backend-api/codex/responses`, `/responses/compact`, or
`/v1/responses/compact` request only when the request carries an image the
bridge cannot carry, and send that request over the raw (non-bridge) Responses
stream path. A request carries such an image when any of the following holds:

1. an `input_image` part anywhere in `input` — a top-level item, nested
   message content, or tool-output content at any depth, in the current turn
   or in replayed history — has an `image_url` that is an external `http://`
   or `https://` URL, with the scheme matched case-insensitively;
2. inline image admission is disabled and the current turn contains an `input_image`;
3. inline image admission is enabled and an image has an unsupported shape or exceeds the decoded bridge budget;
4. `tools` contains a built-in `image_generation` tool.

The current turn is the sequence of `input` items after the last model-output
item. A model-output item is a message with `role = "assistant"` or an item
whose `type` is `reasoning`, `function_call`, `file_search_call`,
`custom_tool_call`, `apply_patch_call`, `tool_search_call`, `web_search_call`,
`mcp_call`, `local_shell_call`, `image_generation_call`, `computer_call`, or
`code_interpreter_call`. When `input` contains no model-output item, all of
`input`
is the current turn.

An `input_image` part whose `image_url` is an inline `data:` URL and which sits
before the last model-output item — including one nested in a replayed
`function_call_output`, `custom_tool_call_output`, or `apply_patch_call_output`
— MUST NOT cause the bypass solely because it appears in history. A supported
image within the budget MUST remain eligible for the bridge under ordinary admission and the other
bypass gates (oversized payload, explicit HTTP upstream transport, recent
upstream WebSocket failure), and the bridge MUST forward those historical
inline images without stripping or rewriting them.

This bypass MUST happen after rejecting unsupported uploaded-image references
and MUST be limited to the current request; subsequent requests that no longer
meet the conditions above MAY continue using the HTTP responses bridge. When
the bypass fires the service MUST record
`http_bridge_routing{stage="bypass",reason="image"}`; it MUST NOT record that
reason for a request that stays bridged.

The raw (non-bridge) path is the source of truth for validation and upstream
error semantics of current-turn images. The bridge MUST NOT hold a request
whose current turn carries an image waiting for `response.created` when
upstream rejects an invalid inline image payload.

The image bypass alone MUST NOT pin the upstream stream transport. Requests
over the decoded bridge budget with inline image admission enabled MUST use
HTTP when portable and fail before sending if they depend on a WS-only
anchor. Other bypassed requests follow ordinary transport precedence.

#### Scenario: Replayed inline image in a historical tool output stays on the bridge

- **GIVEN** the HTTP responses bridge is enabled, `upstream_stream_transport`
  is `"auto"`, and the effective downstream-HTTP policy admits the request to
  the bridge
- **AND** the serialized payload is below the WebSocket frame budget
- **WHEN** a `/v1/responses` request replays full history without
  `previous_response_id`, with `input` = a user message, a `function_call`
  with `call_id = "c1"`, a `function_call_output` with `call_id = "c1"` whose
  `output` array holds `{"type":"input_image","image_url":"data:image/png;base64,..."}`,
  an assistant message, and a final user text message
- **THEN** the request is served through the HTTP responses bridge and not
  through the raw (non-bridge) stream path
- **AND** `http_bridge_routing{stage="bypass",reason="image"}` is not recorded
  for that request
- **AND** the `response.create` sent upstream carries the historical
  `data:` image URL byte-identical to the request

#### Scenario: Nested input_image bypasses bridge

- **GIVEN** the HTTP responses bridge is enabled and inline image admission is disabled
- **WHEN** a Responses request's current turn contains a nested content part
  with `type = "input_image"` — a user message with an inline `data:` image, or
  a `function_call_output` after the last `function_call` whose output holds an
  inline `data:` image
- **THEN** the request is sent through the raw (non-bridge) stream path
- **AND** the HTTP responses bridge is not used for that request
- **AND** `http_bridge_routing{stage="bypass",reason="image"}` is recorded

#### Scenario: External image URL still bypasses the bridge wherever it sits

- **GIVEN** the HTTP responses bridge is enabled
- **WHEN** a Responses request carries an `input_image` part whose `image_url`
  is `https://example.com/cat.png`, either in the current turn or nested in a
  `function_call_output` output array before the last assistant message
- **THEN** the request is sent through the raw (non-bridge) stream path
- **AND** `http_bridge_routing{stage="bypass",reason="image"}` is recorded
- **AND** the upstream transport follows the external-image-URL clause of the
  downstream-HTTP upstream transport precedence

#### Scenario: Image-generation request still bypasses the bridge

- **GIVEN** the HTTP responses bridge is enabled
- **WHEN** a Responses request with text-only `input` includes a top-level
  `{"type":"image_generation"}` tool
- **THEN** the request is sent through the raw (non-bridge) stream path
- **AND** `http_bridge_routing{stage="bypass",reason="image"}` is recorded

#### Scenario: Image bypass does not disable future text bridge use

- **GIVEN** the HTTP responses bridge is enabled
- **WHEN** an image-bearing request bypasses the bridge
- **THEN** the bypass applies only to that request
- **AND** a later request that meets none of the bypass conditions can still use
  the HTTP responses bridge

#### Scenario: Image bypass does not pin the upstream transport

- **GIVEN** the HTTP responses bridge is enabled and inline image admission is disabled
- **AND** `upstream_stream_transport` is `"auto"`
- **WHEN** a Responses request carrying an inline `data:` image below the
  WebSocket frame budget bypasses the bridge
- **THEN** the request MUST NOT be forced onto upstream HTTP
- **AND** the configured transport policy MUST decide its upstream transport

### Requirement: API-key reasoning allowlists reject disallowed explicit efforts

When an authenticated API key has a non-null
`allowedReasoningEfforts` policy, the proxy MUST derive the client-selected
effort from an explicit `reasoning.effort` or a supported model alias and check
each explicit effort in configuration updates before wire-level normalization.
The model's advertised Persistent capability determines whether `disabled`
denotes Persistent for policy checks. Policy values remain exact client-plane
choices: `xhigh` does not authorize `high`, and `ultra` does not authorize
`max`, even where their downstream wire forms coincide. If the client-selected
effort is not in the policy, the
proxy MUST reject the request before quota reservation, account or source
selection, or upstream dispatch. The rejection MUST use HTTP 403, OpenAI error type `permission_error`, code
`reasoning_effort_not_allowed`, and parameter `reasoning.effort`.

The policy MUST apply to Responses, compact Responses, and WebSocket Responses
requests. Its WebSocket error event MUST preserve the same error code and
parameter. It MUST evaluate the client-plane effort before existing
unsupported-effort fallback and `ultra` to `max` upstream-wire aliasing. A
request that omits an effort MUST retain current default behavior.
Applying the policy more than once to the same request, including across a
signed internal HTTP bridge hop, MUST be idempotent and MUST NOT re-authorize
an already-normalized wire value as though it were the original client choice.
Before source-routed Responses traffic is forwarded, accepted reasoning
aliases MUST be aligned with the authorized canonical `reasoning.effort` or
removed so a conflicting alias cannot select a disallowed effort upstream.
Blank alias strings MUST be treated as absent and MUST NOT mask a later
effort-bearing alias during authorization.
Disabled aliases MUST likewise be treated as inactive rather than masking a
separate enabled reasoning alias.
Provider reasoning metadata MUST be merged with enabled controls before effort
authorization instead of masking their implicit `medium` effort.
When no reasoning policy is active, source egress MUST retain existing
provider-shaped reasoning controls and their source-specific fields.
An allowlist MUST also preserve provider-shaped controls that select no effort;
their unrelated fields do not participate in effort authorization.

#### Scenario: Reject max before upstream dispatch

- **GIVEN** an API key with
  `allowedReasoningEfforts: ["minimal", "low", "medium", "high", "xhigh"]`
- **WHEN** a Responses request explicitly supplies `reasoning.effort: "max"`
- **THEN** the proxy returns `403` with code `reasoning_effort_not_allowed`
- **AND** no API-key quota reservation or upstream request is created

#### Scenario: Alias effort is evaluated as the client-selected value

- **GIVEN** an API key with `allowedReasoningEfforts: ["low", "medium"]`
- **WHEN** a client sends the model alias `gpt-5.6-sol-xhigh`
- **THEN** the proxy rejects the request with code `reasoning_effort_not_allowed`
- **AND** does not forward a request upstream

#### Scenario: Omitted effort remains compatible

- **GIVEN** an API key with `allowedReasoningEfforts: ["low", "medium"]`
- **WHEN** a Responses request omits `reasoning.effort` and uses no effort alias
- **THEN** the proxy does not add or replace a reasoning effort
- **AND** the request continues through the existing route

#### Scenario: Effort-less provider controls remain compatible

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies
  `thinking: {"type": "adaptive", "budget_tokens": 2048}` without an effort
- **THEN** the source receives the original `thinking` object

#### Scenario: Source-routed conflicting alias cannot override policy

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies `reasoning.effort: "low"` and
  `thinking: "max"`
- **THEN** the source receives the canonical `reasoning.effort: "low"`
- **AND** it does not receive the conflicting `thinking` alias

#### Scenario: Blank alias cannot hide a disallowed effort

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies `reasoningEffort: " "` and
  `thinking: "max"`
- **THEN** the service returns `403` with code `reasoning_effort_not_allowed`
- **AND** the source receives no request

#### Scenario: Disabled alias cannot hide an enabled effort

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies `thinking: "disabled"` and
  `enable_thinking: true`
- **THEN** the service evaluates the enabled alias as `medium`
- **AND** returns `403` with code `reasoning_effort_not_allowed`
- **AND** the source receives no request

#### Scenario: Provider metadata cannot hide an enabled effort

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies
  `thinking: {"summary": "auto", "enabled": true}`
- **THEN** the service evaluates the enabled control as `medium`
- **AND** returns `403` with code `reasoning_effort_not_allowed`
- **AND** the source receives no request

#### Scenario: Effort-less provider control survives beside an allowed effort

- **GIVEN** a source-routed model and an API key with
  `allowedReasoningEfforts: ["low"]`
- **WHEN** a Responses request supplies `reasoning.effort: "low"` and
  `thinking: {"type": "adaptive", "budget_tokens": 2048}`
- **THEN** the source receives both the authorized canonical effort and the
  original `thinking` object
