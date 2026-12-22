## MODIFIED Requirements

### Requirement: Antigravity account enrollment
Operators SHALL enroll Antigravity accounts by Google browser sign-in or by importing a credential file. Browser sign-in MUST use PKCE (S256), offline access with consent, the native CLI's unified client with its login scope, and the remote paste redirect. When the code's token lacks the Cloud Code or email scope, the grant SHALL be refreshed once for its full scope set before use. Import SHALL accept the agy credential export, OmniRoute and CLIProxyAPI shapes. Each account SHALL store the client that issued its grant and refresh only with that client; stored credentials and imported files without a client marker belong to the consumer client. Enrollment MUST verify a refreshable grant, resolve the Google subject and email, and discover or onboard the Cloud Code project before an account is stored. New accounts MUST be created paused. Credentials MUST be encrypted at rest and never returned by dashboard responses.

#### Scenario: Browser enrollment
- **WHEN** an operator starts sign-in, approves in the browser and pastes the returned code
- **THEN** the account is created paused with its email, project, tier and a persisted per-account session ID

#### Scenario: Account enrolled before the unified client
- **WHEN** an account's stored credentials name no client
- **THEN** its grant is refreshed with the consumer client and needs no new sign-in

#### Scenario: Non-refreshable import
- **WHEN** an imported file has no refresh token or the token cannot be refreshed
- **THEN** no account is created and the error names the refresh failure

#### Scenario: Duplicate subject
- **WHEN** an operator enrolls a Google subject that is already enrolled
- **THEN** enrollment is rejected without changing the existing account

### Requirement: Native Antigravity client identity
Every Cloud Code request SHALL send exactly the native CLI header set: `User-Agent: antigravity/cli/<version> (aidev_client; os_type=<os>; arch=<arch>; cl=<changelist>; auth_method=consumer)`, bearer authorization, JSON content type and gzip accept-encoding, and no `Accept` header. Requests with a token of the unified client SHALL add `X-Aicode-Account-Track: consumer`; requests with a consumer-client token MUST NOT carry it. Google OAuth token and userinfo requests SHALL omit `Accept` as well, as Go's HTTP client does. The version and changelist MUST come from one verified identity record; a version MUST NOT be sent with another build's changelist or without a changelist. The platform profile SHALL be one persisted deployment setting. Each upstream request SHALL use one identity snapshot.

#### Scenario: Seeded identity
- **WHEN** no version check has succeeded yet
- **THEN** requests use the seeded verified CLI 1.4.10 record with changelist 1009308193

### Requirement: Antigravity Responses adaptation
Responses requests SHALL be sent to `v1internal:streamGenerateContent?alt=sse` with the native envelope: project, `agent/<cascade>/<unix_ms>/<trajectory>/<step>` request ID, `userAgent: antigravity`, `requestType: agent`, the per-account session ID and labels derived from the conversation. The `used_claude` and `used_claude_conservative` history labels SHALL be omitted, and `used_non_gemini_model` SHALL be `true`, as the native CLI reports it. Instructions SHALL become `systemInstruction`; messages, tool calls, tool outputs and images SHALL map to Gemini contents with exactly one adjacent function response per function call, paired by call ID. Tool schemas SHALL be compiled to the Gemini OpenAPI dialect without changing argument literals; invalid tool names SHALL be encoded reversibly. Declared schema `properties` and replayed function-call arguments SHALL order object keys by byte order at every depth, as the CLI encodes them from Go maps. Freeform tools SHALL round-trip raw input exactly and emit custom tool events. `tool_choice` none, auto, required and specific function SHALL keep their semantics; `none` SHALL keep the tool declarations and send calling mode `NONE`, so the cached prompt prefix stays unchanged.

#### Scenario: Freeform patch
- **WHEN** the model calls the freeform `apply_patch` tool
- **THEN** the client receives a custom tool call whose input equals the generated text byte for byte

#### Scenario: Tool calls forbidden for one turn
- **WHEN** a request with declared tools sets `tool_choice` to `none`
- **THEN** Cloud Code receives the same declarations as with `auto` and calling mode `NONE`

#### Scenario: Parallel calls with reversed outputs
- **WHEN** history contains two calls followed by their outputs in reverse order
- **THEN** Gemini receives each function response matched to its call ID

## ADDED Requirements

### Requirement: Antigravity connection reuse
After a finish reason the gateway SHALL deliver the response's remaining events, then read the upstream body to its end
for at most two seconds so the connection returns to the pool. A body that does not end in that time SHALL be closed
without affecting the completed response.

#### Scenario: Finished stream
- **WHEN** Cloud Code ends the body right after the finish reason
- **THEN** the next request to Cloud Code can use the same connection

#### Scenario: Body that stays open
- **WHEN** the body is still open two seconds after the finish reason
- **THEN** the connection is closed and the client's response remains completed
