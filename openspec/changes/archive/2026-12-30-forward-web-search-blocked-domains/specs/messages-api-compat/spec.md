## ADDED Requirements

### Requirement: Web search domain filters are forwarded

Translated Anthropic web search SHALL carry the client's nonempty `allowed_domains` and `blocked_domains` lists in
the hosted web search tool's `filters` under the same names. Empty lists SHALL be omitted, and a tool without any
nonempty list SHALL carry no `filters`. A `blocked_domains` filter made of nonblank strings SHALL NOT by itself tie a
request to one account.

#### Scenario: Block list
- **WHEN** Claude Code declares web search with `blocked_domains: ["spam.test"]`
- **THEN** the upstream web search tool carries `filters: {"blocked_domains": ["spam.test"]}`

#### Scenario: Empty lists
- **WHEN** both domain lists are empty
- **THEN** the upstream web search tool carries no `filters`

#### Scenario: Moving to another account
- **GIVEN** a self-contained request whose only domain filter is a valid `blocked_domains` list
- **WHEN** the proxy checks whether the request can move to another account
- **THEN** the filter does not prevent the move
