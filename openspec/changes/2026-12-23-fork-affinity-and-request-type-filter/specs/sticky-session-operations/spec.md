## ADDED Requirements

### Requirement: Forked Codex threads start on their source thread's account

When a thread-scoped Codex request declares `forked_from_thread_id` in its turn metadata and its own thread has no prompt-cache mapping, selection SHALL prefer the account mapped to the source thread in the same process session, ahead of the process-session preference. A WebSocket frame's own turn metadata SHALL outrank the handshake header.

#### Scenario: Source thread left the process account
- **GIVEN** a process session prefers account A and one of its threads is now mapped to account B
- **WHEN** a fork of that thread sends its first request
- **THEN** the fork is served by account B

#### Scenario: Fork already has a mapping
- **WHEN** a fork that is already mapped to an account sends another request
- **THEN** its own mapping decides, regardless of the source thread's account

### Requirement: Fork source preference is soft and read-only

The source-thread preference MUST NOT override required or continuity owners, and MUST NOT create, rebind or refresh the source thread's mapping. When the source account cannot take the request, normal selection SHALL apply.

#### Scenario: Source account cannot take the request
- **GIVEN** the source thread's account is unavailable
- **WHEN** the fork sends its first request
- **THEN** normal selection chooses another eligible account
- **AND** the mappings of the source thread and the process session are unchanged
