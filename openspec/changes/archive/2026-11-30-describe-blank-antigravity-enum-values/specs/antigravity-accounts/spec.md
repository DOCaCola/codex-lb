## ADDED Requirements

### Requirement: Blank enum values are described instead of declared
When a tool schema's string enum contains an empty or whitespace-only value, the system SHALL omit that enum from the
Cloud Code function declaration and list all of its allowed values, unchanged, in the field's description.

#### Scenario: Enum with an empty value
- **WHEN** a tool parameter declares `enum: ["", "all"]`
- **THEN** the declaration sent to Cloud Code has no enum for that parameter and its description lists `""` and `"all"`
