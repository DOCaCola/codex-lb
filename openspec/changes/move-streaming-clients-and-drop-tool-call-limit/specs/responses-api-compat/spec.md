## ADDED Requirements

### Requirement: Stream delivery options do not bind a request to an account
The account-neutral replay check SHALL accept `stream_options` that contain only `include_obfuscation` and
`reasoning_summary_delivery` with string, boolean or null values. Any other option SHALL keep the request
account-bound with refusal reason `stream_options`.

#### Scenario: Streaming client moves accounts
- **WHEN** a complete resend carries `stream_options.reasoning_summary_delivery` and its owner account is unavailable
- **THEN** the options do not prevent another account from serving it

#### Scenario: Unknown option
- **WHEN** a resend carries another stream option
- **THEN** it stays on its owner account

### Requirement: Tool call limits stay off the Codex backend
Requests to the Codex backend SHALL omit `max_tool_calls`, which the backend rejects with HTTP 400. Model sources SHALL
receive the client's value.

#### Scenario: Client limits its tool calls
- **WHEN** a Responses request with `max_tool_calls` is served by a Codex account
- **THEN** the upstream request omits the field
