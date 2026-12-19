# model-source-routing delta

## ADDED Requirements

### Requirement: Explicit compact source selection honors native ownership

Both Codex and v1 compact requests SHALL check original file ownership before source dispatch. Scoped native previous-response and turn-state owners MUST take precedence over generic sources including disabled matches. Explicit provider translations MUST retain their existing history materialization and reject nonportable state.

#### Scenario: Source collision
- **WHEN** a generic source claims the model of an owned compact request
- **THEN** native ownership resolution runs without forwarding history to the source
