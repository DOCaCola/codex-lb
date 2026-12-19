## ADDED Requirements

### Requirement: Turbo changes apply on reused connections

Codex requests MUST resolve the selected account's committed Turbo policy on each new turn, including direct WebSockets and the HTTP Responses bridge. Changes MUST preserve account affinity, the open socket, prompt cache identity and valid response anchors. An in-flight response MUST keep its original accounting. The proxy MUST propagate changes through the routing cache and keep API-key tier enforcement authoritative.

#### Scenario: Enable and cancel during a conversation
- **WHEN** Turbo is enabled, changed or cancelled between requests on an open connection
- **THEN** the next request uses the current permitted tier for either Persistent or a fixed effort
- **AND** the proxy keeps the original connection and records the tier sent

#### Scenario: Automatic cancellation on a reused connection
- **WHEN** a weekly reset with auto-off or a global Fast prohibition ends Turbo
- **THEN** subsequent requests on the connection no longer carry a Turbo override

#### Scenario: Concurrent refresh
- **WHEN** a routing cache refresh reads older state while an operator changes Turbo
- **THEN** the refresh cannot undo the newer local change
- **AND** subsequent committed changes from another replica are applied on refresh
