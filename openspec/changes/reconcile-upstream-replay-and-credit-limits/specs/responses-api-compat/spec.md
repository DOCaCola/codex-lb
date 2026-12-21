## ADDED Requirements

### Requirement: Completed output ownership on a replaced connection

The proxy MUST discard completed-output signatures together with connection-local anchors on reconnect, including reconnects to the same account. Trimming a proven echo from an anchored request MUST preserve the complete history for a fresh replay.

#### Scenario: Same account with a new connection
- **WHEN** a session replaces its connection and the client resends a prior response's outputs
- **THEN** the old connection's signatures cannot remove those outputs from a fresh request
