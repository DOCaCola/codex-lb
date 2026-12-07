## MODIFIED Requirements

### Requirement: Overflow compaction destination protocol
Subscription overflow with a terminal compaction trigger MUST use source synthetic compaction and preserve the overflow admission claims, attribution and settlement lifecycle.

#### Scenario: Compaction overflows to a source
- **WHEN** subscription overflow selects a source for a terminal compaction request
- **THEN** the source receives a streaming summarization turn and the client receives a proxy compaction envelope

### Requirement: Source-owned terminal compaction uses the selected model source

Terminal compaction requests SHALL participate in Responses model-source
selection on the HTTP route. A selected source SHALL receive an ordinary,
streaming summarization request rather than the private
`compaction_trigger` protocol. The request MUST omit tools, tool choice,
parallel tool calls, input-carried `additional_tools`, structured-output
controls and the terminal trigger; it MUST reject unresolved continuation identifiers and append
the Codex handoff-summary instruction and replace image inputs with an explicit
omission marker.

When a model source receives replayed compaction history that was minted by a
native backend and cannot be decoded by codex-lb, the proxy MUST reject the request
with an actionable history-unavailable error rather than silently losing history.

#### Scenario: Source model summarizes through its normal Responses API

- **GIVEN** an enabled Responses-capable model source serves model `m`
- **WHEN** the HTTP Responses request for `m` ends with a terminal
  `compaction_trigger`
- **THEN** the selected source receives a normal streaming Responses request
- **AND** it receives neither the trigger nor any top-level or input-carried
  tool surface

#### Scenario: Native opaque history switches to a source

- **GIVEN** input contains a native compaction item that codex-lb cannot decode
- **WHEN** the next request is routed to a model source
- **THEN** the client receives an actionable history-unavailable error
- **AND** it does not receive the opaque encrypted item

## ADDED Requirements

### Requirement: Source compaction streams its summarization turn

Source compaction SHALL select a source whose model supports streaming, stream
the summarization turn and derive the checkpoint from the completed terminal
response with the existing completeness, truncation and output checks. A source
failure terminal SHALL be relayed unchanged and an invalid summary SHALL produce
`model_source_compaction_invalid`. The compact endpoint SHALL collect the same
stream into its JSON envelope.

#### Scenario: Source fails mid-summary
- **WHEN** the summarization stream ends in a failure terminal
- **THEN** the client receives that failure and no compaction checkpoint

#### Scenario: Compact endpoint
- **WHEN** the compact endpoint routes to a source
- **THEN** the source receives a streaming request and the client receives the JSON compaction envelope

### Requirement: Streamed source compaction keeps the client alive

A streamed compaction answer SHALL carry the route's keepalive frame on every
idle interval until the checkpoint or failure is ready; native Codex clients
SHALL receive the typed `codex.keepalive` event. A client that leaves before
the checkpoint SHALL close the source stream, and the request SHALL be recorded
as cancelled.

#### Scenario: Slow summary stays alive
- **WHEN** a source needs longer than the keepalive interval to finish a compaction summary
- **THEN** the native Codex client receives `codex.keepalive` events until the compaction checkpoint arrives

#### Scenario: Client leaves during the summary
- **WHEN** the client disconnects before the source completes the summary
- **THEN** the source stream is closed and the request log records the attempt as cancelled

### Requirement: WebSocket source turns keep pending native clients alive

The model-source WebSocket relay SHALL send `codex.keepalive` events with
status `pending_response_created` to native Codex clients on every keepalive
interval while a source turn has not yet yielded its stream, and SHALL stop
before relaying the turn's first event.

#### Scenario: Long prompt processing on a WebSocket
- **WHEN** a source takes longer than the keepalive interval to produce its first content frame
- **THEN** the native Codex client receives pending keepalives before the turn's events
