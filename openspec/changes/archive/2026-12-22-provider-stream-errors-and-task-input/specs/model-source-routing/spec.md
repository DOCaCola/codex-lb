## ADDED Requirements

### Requirement: Source stream errors reach the client as failures

A JSON object with an `error` object or nonblank `error` string that a source writes into its Responses stream without
a `data:` field SHALL be treated as an `error` event, by the relay and by usage accounting alike. Other content without
a `data:` field SHALL be relayed unchanged. Every source `error` event, typed or typeless, SHALL reach the client as
`response.failed` with the source's message and a string code, for OpenAI SDK clients and native Codex clients, over
HTTP and WebSocket.

#### Scenario: Plain JSON error in the stream

- **WHEN** a source sends `response.created` and then `{"error":{"code":502,"message":"Provider overloaded"}}` without a `data:` field
- **THEN** the client receives `response.failed` with the message "Provider overloaded"
- **AND** the request log records an error with that message

#### Scenario: Error split over several lines

- **WHEN** the plain JSON error is pretty-printed, followed by `data: [DONE]`, or ends the stream without a blank line
- **THEN** the client receives the same failure

#### Scenario: Native Codex over WebSocket

- **WHEN** a source ends a native Codex WebSocket turn with an error whose code Codex does not know
- **THEN** the turn ends with `response.failed` instead of waiting for the client's idle timeout

### Requirement: Task input is a user message for provider accounts

For OpenRouter and OpenAI API accounts, the proxy SHALL send canonical Codex external task input, as defined for
translated Claude requests, as a user message with its complete text and images in order. Retained history SHALL keep the
original item. User-defined `openai_compatible` sources SHALL receive the item unchanged.

#### Scenario: Scheduled run on an OpenRouter model

- **WHEN** Codex starts a turn on an OpenRouter model with a `function_call_output` that has an ID, name and namespace but no call ID
- **THEN** OpenRouter receives a user message with the output's text

#### Scenario: Ordinary tool output

- **WHEN** a `function_call_output` has a call ID
- **THEN** it is sent as a tool output
