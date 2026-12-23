## ADDED Requirements

### Requirement: Sampling controls with Claude thinking

When a translated Claude request has thinking on, the gateway SHALL forward `temperature: 1` or `top_p: 0.99`. It MUST
reject any other value, and both fields together, before upstream dispatch with an error that names the field. Requests
without thinking SHALL forward both fields unchanged.

#### Scenario: Accepted value

- **WHEN** a request with thinking on sends `top_p: 0.99`
- **THEN** Claude receives `top_p: 0.99`

#### Scenario: Both fields

- **WHEN** a request with thinking on sends `temperature: 1` and `top_p: 0.99`
- **THEN** the gateway returns HTTP 400 naming `top_p`

### Requirement: T3 Code is native Claude Code

The gateway SHALL accept the `t3-code` entrypoint in the Claude Code user agent as native, under the same version,
header and identity conditions as Claude Code's own entrypoints.

#### Scenario: T3 Code request

- **WHEN** a request that meets the native conditions carries `claude-cli/2.1.357 (external, t3-code, agent-sdk/0.3.276)`
- **THEN** it is handled as native Claude Code
