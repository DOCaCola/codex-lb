## ADDED Requirements

### Requirement: Request logs name Persistent mode

A native request log whose effort is wire `disabled` for a model that offers Persistent
SHALL record `reasoning_effort` as `persistent` and `upstream_reasoning_effort` as
`disabled`, on every transport and for compaction. Other efforts are recorded unchanged.

#### Scenario: Persistent turn is logged by its mode
- **WHEN** a Codex client sends `gpt-6.3-astra` with `reasoning.effort: "disabled"` over WebSocket
- **THEN** the request log shows effort `persistent` and upstream effort `disabled`

### Requirement: API-key reasoning allowlists recognize Persistent mode

API-key reasoning allowlists SHALL evaluate a client effort of `disabled` as
`persistent` when the request's model offers Persistent. The forwarded request keeps
`disabled`, and repeated policy evaluation of the same request stays idempotent.

#### Scenario: Allowlist permits Persistent
- **GIVEN** an API key with `allowedReasoningEfforts: ["high", "persistent"]`
- **WHEN** a Codex client sends `gpt-6.3-astra` with `reasoning.effort: "disabled"`
- **THEN** the request is accepted and upstream receives `disabled`

#### Scenario: Allowlist without Persistent
- **GIVEN** an API key with `allowedReasoningEfforts: ["high"]`
- **WHEN** the same request arrives
- **THEN** the proxy rejects it with code `reasoning_effort_not_allowed` naming `persistent`
