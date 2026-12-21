## ADDED Requirements

### Requirement: Credit rates for current Codex text models

The service MUST price GPT-6.2 Astra, GPT-6.3 Astra and GPT-6.2 Sol with published Codex text credit rates independently of USD pricing. The GPT-6.2 Ultrafast multiplier MUST follow the purchased-credit schedule at request time.

#### Scenario: An Ultrafast turn spans the promotion boundary
- **WHEN** a GPT-6.2 Sol request starts before March 1, 2027 Pacific time and finishes after the cutoff
- **THEN** its credit charge uses the original 3x multiplier and a new request uses 6x

#### Scenario: An unpriced provider has no credit limit
- **WHEN** a key without a credit rule uses a model without a Codex credit price
- **THEN** normal token and USD settlement including provider cache writes and unknown costs remains available
