## ADDED Requirements

### Requirement: Codex catalog advertises Persistent mode

The Codex catalog SHALL list the level `persistent` for a model only when upstream
lists it, the request's `client_version` is Codex 0.177.0 or newer (suffixes after the
numeric version ignored), and the entry has non-empty
`model_messages.persistent_instructions` and a positive
`model_messages.persistent_turn_budget.budget_seconds`. `persistent` MUST NOT be
the default level.

#### Scenario: Current client sees Persistent
- **GIVEN** `gpt-6.3-astra` lists `persistent` with persistent instructions and an 86400-second budget
- **WHEN** Codex 0.177.0 fetches the catalog
- **THEN** the entry lists `persistent` among its reasoning levels and its default stays `low`

#### Scenario: Older client does not see Persistent
- **WHEN** Codex 0.176.2 or a request without `client_version` fetches the same catalog
- **THEN** the entry omits `persistent` and keeps its other levels

#### Scenario: Incomplete harness
- **GIVEN** the entry lacks `persistent_instructions` or has a zero budget
- **WHEN** Codex 0.177.0 fetches the catalog
- **THEN** the entry omits `persistent`

### Requirement: Compaction routes respect Persistent mode

`persistent` MUST NOT be a compaction-route effort: a route configured with it is
incompatible (`effort_unsupported`), and the route settings MUST NOT offer it. When a
native compaction request carries wire effort `disabled` for a model that offers
Persistent, a route that sets no effort and whose compaction model does not offer
Persistent MUST be skipped for that request and logged with reason
`persistent_unsupported`; compaction then runs on the coding model.

#### Scenario: Persistent compaction stays on the coding model
- **GIVEN** an active route `gpt-6.3-astra -> gpt-6-luna` without an effort, and `gpt-6-luna` does not offer Persistent
- **WHEN** a Codex client compacts `gpt-6.3-astra` at wire effort `disabled`
- **THEN** upstream receives `model=gpt-6.3-astra` and `reasoning.effort=disabled`

#### Scenario: Route with its own effort still applies
- **GIVEN** the same route with effort `low`
- **WHEN** the same compaction request arrives
- **THEN** upstream receives `model=gpt-6-luna` and `reasoning.effort=low`

## MODIFIED Requirements

### Requirement: Dashboard model metadata exposes supported reasoning efforts

When serving `GET /api/models`, the system MUST expose the supported reasoning
efforts advertised by each public model catalog entry. The response MUST include
new upstream-supported efforts such as `max` and `ultra` instead of filtering
them out. It MUST NOT include `persistent`: the consumers of this list (automations
and API-key enforcement) have no client harness for that mode.

#### Scenario: Dashboard model list exposes GPT-5.6 reasoning efforts

- **WHEN** the model catalog contains `gpt-5.6-sol` with supported efforts `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`
- **WHEN** a client calls `GET /api/models`
- **THEN** the `gpt-5.6-sol` entry's `supportedReasoningEfforts` includes `max` and `ultra`
- **AND** `defaultReasoningEffort` reflects the catalog default

#### Scenario: Dashboard model list omits Persistent

- **WHEN** the model catalog contains `gpt-6.3-astra` with supported efforts including `persistent`
- **WHEN** a client calls `GET /api/models`
- **THEN** the entry's `supportedReasoningEfforts` does not include `persistent`
