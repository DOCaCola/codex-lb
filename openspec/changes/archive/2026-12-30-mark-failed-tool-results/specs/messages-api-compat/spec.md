## ADDED Requirements

### Requirement: Failed tool results stay recognizable

When a `tool_result` carries `is_error: true`, the translated function call output SHALL start with the marker
`[tool error]`, because Responses tool outputs have no error field. Text output SHALL follow the marker after a
space. A multi-part output SHALL gain a leading text part holding the marker and a line break, with the original
parts unchanged after it. An empty output SHALL become the marker alone. Results without `is_error: true` SHALL
NOT be marked.

#### Scenario: Failed command
- **WHEN** Claude Code replays a `tool_result` with `is_error: true` and the text `exit code 1`
- **THEN** the upstream function call output is `[tool error] exit code 1`

#### Scenario: Failed tool with several parts
- **WHEN** a failed `tool_result` carries an array of text and image blocks
- **THEN** the upstream output starts with a text part holding the marker, followed by the translated blocks in order

#### Scenario: Failed tool without output
- **WHEN** a failed `tool_result` has no content
- **THEN** the upstream function call output is `[tool error]`

#### Scenario: Successful tool
- **WHEN** a `tool_result` omits `is_error` or sets it to `false`
- **THEN** its output is translated without a marker
