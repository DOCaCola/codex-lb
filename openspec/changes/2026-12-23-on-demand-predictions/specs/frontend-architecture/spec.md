## ADDED Requirements

### Requirement: Model catalogue sets composer predictions

The Settings model catalogue SHALL show a "Predictions" select per model with Default, Automatic, On demand and Off that
saves immediately. The Default option SHALL name the mode it resolves to. Models without predictions SHALL show a dash,
and redirect sources SHALL refer to the served model. The card SHALL state that each prediction re-reads the whole chat
and spends the model's quota or credit.

#### Scenario: Operator allows automatic predictions on Claude
- **WHEN** the operator changes `anthropic/claude-opus-5-5` from "Default (On demand)" to "Automatic"
- **THEN** the choice is saved and the row shows "Automatic"

#### Scenario: Read-only user
- **WHEN** a read-only user opens the model catalogue
- **THEN** every "Predictions" select is disabled
