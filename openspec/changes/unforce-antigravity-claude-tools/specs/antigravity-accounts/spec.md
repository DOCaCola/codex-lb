## MODIFIED Requirements

### Requirement: Antigravity Responses adaptation
Responses requests SHALL be sent to `v1internal:streamGenerateContent?alt=sse` with the native envelope: project, `agent/<cascade>/<unix_ms>/<trajectory>/<step>` request ID, `userAgent: antigravity`, `requestType: agent`, the per-account session ID and labels derived from the conversation. The `used_claude` and `used_claude_conservative` history labels SHALL be omitted, and `used_non_gemini_model` SHALL be `true`, as the native CLI reports it. Instructions SHALL become `systemInstruction`; messages, tool calls, tool outputs and images SHALL map to Gemini contents with exactly one adjacent function response per function call, paired by call ID. Tool schemas SHALL be compiled to the Gemini OpenAPI dialect without changing argument literals; invalid tool names SHALL be encoded reversibly. Declared schema `properties` and replayed function-call arguments SHALL order object keys by byte order at every depth, as the CLI encodes them from Go maps. Freeform tools SHALL round-trip raw input exactly and emit custom tool events. `tool_choice` none, auto, required and specific function SHALL keep their semantics; `none` SHALL keep the tool declarations and send calling mode `NONE`, so the cached prompt prefix stays unchanged. For Claude models that reject forced tool use, `required` and a specific tool SHALL be sent like `auto`, still failing when the tool is not declared, and a requested JSON schema SHALL be sent as a system instruction instead of a response schema, with or without tools.

#### Scenario: Freeform patch
- **WHEN** the model calls the freeform `apply_patch` tool
- **THEN** the client receives a custom tool call whose input equals the generated text byte for byte

#### Scenario: Tool calls forbidden for one turn
- **WHEN** a request with declared tools sets `tool_choice` to `none`
- **THEN** Cloud Code receives the same declarations as with `auto` and calling mode `NONE`

#### Scenario: Parallel calls with reversed outputs
- **WHEN** history contains two calls followed by their outputs in reverse order
- **THEN** Gemini receives each function response matched to its call ID

#### Scenario: Forced tool on a model that rejects it
- **WHEN** a request to Claude Opus 5.5 requires a declared tool
- **THEN** Cloud Code receives the same request as with `auto`, without a calling mode

#### Scenario: Structured output on a model that rejects forced tools
- **WHEN** a request to Claude Opus 5.5 asks for a JSON schema
- **THEN** the system instruction contains the schema and the generation config contains no response type or schema
