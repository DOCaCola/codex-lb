## MODIFIED Requirements

### Requirement: API keys can enforce extended reasoning efforts

The dashboard API key CRUD surface MUST allow callers to persist optional
enforced reasoning efforts advertised by the model catalog, including extended
GPT-5.6 efforts `max` and `ultra`. It MUST reject `persistent` as an enforced
effort: forcing the mode onto every request would send it without the Codex client's
Persistent instructions and turn budget.

#### Scenario: API key accepts extended enforced reasoning effort on create

- **WHEN** a dashboard client creates an API key with `enforcedReasoningEffort: "ultra"`
- **THEN** the request is accepted
- **AND** the response returns `enforcedReasoningEffort: "ultra"`

#### Scenario: API key accepts extended enforced reasoning effort on update

- **WHEN** a dashboard client updates an API key with `enforcedReasoningEffort: "max"`
- **THEN** the request is accepted
- **AND** the response returns `enforcedReasoningEffort: "max"`

#### Scenario: API key rejects Persistent as enforced effort

- **WHEN** a dashboard client creates or updates an API key with `enforcedReasoningEffort: "persistent"`
- **THEN** the dashboard API returns 400
- **AND** the API key is not changed

### Requirement: API keys can restrict client-selected reasoning efforts

API-key surfaces SHALL expose an optional `allowedReasoningEfforts` list; `null`
means unrestricted. A list MUST be non-empty, contain only `minimal`, `low`,
`medium`, `high`, `xhigh`, `max`, `ultra` and `persistent`, and be returned
trimmed, lowercased, de-duplicated and in that order. It MUST be mutually exclusive
with `enforcedReasoningEffort`, checked against the effective persisted state and in
the database. A malformed stored list MUST stay fail-closed.

#### Scenario: Create an effort-selectable key

- **WHEN** an administrator creates an API key with
  `allowedReasoningEfforts: ["XHIGH", "low", "high", "low"]`
- **THEN** the response returns `allowedReasoningEfforts` as
  `["low", "high", "xhigh"]`
- **AND** `enforcedReasoningEffort` is null

#### Scenario: Persistent is ordered after the other efforts

- **WHEN** an administrator creates an API key with
  `allowedReasoningEfforts: ["persistent", "high"]`
- **THEN** the response returns `allowedReasoningEfforts` as `["high", "persistent"]`

#### Scenario: Reject an empty allowlist

- **WHEN** an administrator creates or updates an API key with
  `allowedReasoningEfforts: []`
- **THEN** the dashboard API returns 400
- **AND** the API key is not changed

#### Scenario: Reject conflicting reasoning policies on update

- **GIVEN** an API key has `enforcedReasoningEffort: "low"`
- **WHEN** an administrator updates only `allowedReasoningEfforts` to
  `["low", "medium"]`
- **THEN** the dashboard API returns 400
- **AND** the existing fixed effort remains unchanged

#### Scenario: Existing key remains unrestricted

- **GIVEN** an API key created before `allowedReasoningEfforts` existed
- **WHEN** it is read or used without that field configured
- **THEN** its response contains `allowedReasoningEfforts: null`
- **AND** no reasoning-effort allowlist is applied

#### Scenario: Unrelated edit preserves a malformed fail-closed policy

- **GIVEN** an API key exposes an empty allowlist sentinel for malformed stored
  policy data
- **WHEN** an administrator changes only its name
- **THEN** the dashboard update omits `allowedReasoningEfforts`
- **AND** the malformed persisted policy is not replaced with null

#### Scenario: Concurrent policy conflict returns a validation error

- **GIVEN** concurrent updates try to set a fixed effort and an allowlist on
  the same unrestricted key
- **WHEN** the database mutual-exclusion constraint rejects the losing update
- **THEN** the dashboard API returns its normal invalid API-key payload error
