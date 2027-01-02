## ADDED Requirements

### Requirement: Antigravity continuation stop
The Gemini finish reason `CONTINUATION` SHALL end the response as incomplete with `max_output_tokens`, as `MAX_TOKENS` does.

#### Scenario: Answer reaches the output cap
- **WHEN** Gemini delivers text and finishes with `CONTINUATION`
- **THEN** the client keeps the text and receives `response.incomplete` with reason `max_output_tokens`
