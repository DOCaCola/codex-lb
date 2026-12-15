## ADDED Requirements

### Requirement: Inline tool additions
On models that accept mid-conversation tool changes, the function, custom and namespaced tools that an `additional_tools` item after the first conversation item adds SHALL be declared in place instead of at top level: as `tool_addition` blocks in a system turn of their own, placed after the next user turn in history order with other waiting system content. Such requests SHALL send the `mid-conversation-tool-changes-2026-07-01` and `inline-tools-2026-09-15` betas.

#### Scenario: Tool added mid-conversation
- **WHEN** a bundle after the first user turn adds a function tool on a model that accepts mid-conversation tool changes
- **THEN** the top-level tools and the earlier messages are unchanged, the tool is declared in a system turn after the next user turn, and the request sends both betas

#### Scenario: Call before the declaration can stand
- **WHEN** an assistant turn calls an added tool before a user turn follows the bundle
- **THEN** that tool is declared at top level and the bundle's other tools stay in place

#### Scenario: Hosted tool in a later bundle
- **WHEN** a later bundle adds a hosted tool such as web search
- **THEN** it is declared at top level

#### Scenario: Model without mid-conversation tool changes
- **WHEN** the model is Sonnet 5 or a legacy system-reminder model
- **THEN** every bundled tool is declared at top level

#### Scenario: Cache breakpoints
- **WHEN** a declaration turn follows the last user turn
- **THEN** it carries no cache breakpoint, and the newest system turn with content after the last user turn keeps it
