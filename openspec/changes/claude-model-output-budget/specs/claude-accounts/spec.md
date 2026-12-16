## REMOVED Requirements

### Requirement: Automatic Claude token capabilities

**Reason**: It combined model limits, client catalog context and a fixed 64000 output default. The default is replaced by the model maximum; the other behaviors are restated unchanged as separate requirements.

**Migration**: See Claude model token limits, Claude client catalog context and Claude output budgets. No operator action is required.

## ADDED Requirements

### Requirement: Claude model token limits
Claude model selections SHALL contain model identifiers only. Token limits SHALL derive from authenticated discovery with explicitly maintained model metadata for absent fields. Discovery SHALL take precedence. Unknown models missing either limit SHALL remain unavailable with a diagnostic. The dashboard SHALL NOT display token editors or a limits summary for Claude selections. Existing selected IDs SHALL survive upgrade, but old manual limits MUST NOT remain active.

#### Scenario: Discovery precedence
- **WHEN** discovery reports 128000 output tokens for a model whose maintained metadata differs
- **THEN** the model's output maximum is 128000

#### Scenario: Unknown limits
- **WHEN** a model lacks discovered and maintained limits
- **THEN** it cannot be newly enabled and no guessed limit is advertised

#### Scenario: Obsolete override
- **WHEN** a model-selection update contains a manual token limit
- **THEN** it is rejected rather than silently stored or ignored

### Requirement: Claude client catalog context
Client catalogs SHALL advertise the resolved input capacity as both the default context and max_context_window, with 95% effective context and no auto-compaction threshold, so the Codex client derives compaction from the reported window. This policy SHALL apply to existing projections at catalog construction without altering persisted capabilities. A smaller working window is set only through the shared model catalogue override.

#### Scenario: Discovered limits
- **WHEN** discovery reports 1000000 input and 128000 output tokens
- **THEN** provider capability remains 1000000/128000 while clients receive 1000000 default and maximum context, 95% effective context and no compaction threshold

#### Scenario: Smaller model capacity
- **WHEN** discovery reports 200000 input tokens
- **THEN** the default and maximum context remain 200000 with no compaction threshold

#### Scenario: Existing account projection
- **WHEN** an existing projection contains a 1M capacity and an old compaction hint
- **THEN** catalog construction advertises the 1M capacity without a compaction threshold and without rewriting its provider capability

### Requirement: Claude output budgets
Native and translated explicit output budgets SHALL be accepted within the resolved model maximum. A translated request without an output budget SHALL use the resolved model maximum; the gateway SHALL NOT impose a lower default.

#### Scenario: Omitted output budget
- **WHEN** a translated request without `max_output_tokens` targets a model whose resolved maximum is 128000
- **THEN** the Claude request carries `max_tokens` 128000

#### Scenario: Explicit output budget
- **WHEN** a translated request asks for 8192 output tokens, or for more than the model maximum
- **THEN** the first carries `max_tokens` 8192 and the second is rejected

### Requirement: Claude thinking token reporting
Reasoning tokens on Claude log rows and in Responses usage SHALL be Anthropic's reported `output_tokens_details.thinking_tokens`, a part of output tokens. Without that field, reasoning tokens SHALL remain unknown.

#### Scenario: Reported thinking tokens
- **WHEN** a usage update reports `thinking_tokens` 900 of 1000 output tokens
- **THEN** the log row and Responses usage report 900 reasoning tokens within the 1000 output tokens

