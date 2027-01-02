## ADDED Requirements

### Requirement: Repeated native instructions are sent once
For Codex client versions from 0.147.0 up to, but not including, 1.0.0, the Codex catalog SHALL omit `base_instructions` from an entry whose non-empty `model_messages.instructions_template` is identical. Entries whose fields differ, or that carry only `base_instructions`, SHALL be unchanged. All other clients SHALL receive both fields. The announced catalog tag SHALL match the form the client is served.

#### Scenario: Current Codex client
- **WHEN** a client requests the catalog with `client_version=0.180.0` and a model's two instruction fields are identical
- **THEN** the entry carries only `model_messages.instructions_template`

#### Scenario: Older client
- **WHEN** a client requests the catalog with `client_version=0.146.0`
- **THEN** the entry carries both fields

#### Scenario: Entry without a template
- **WHEN** a routed model carries only `base_instructions`
- **THEN** every client receives it
