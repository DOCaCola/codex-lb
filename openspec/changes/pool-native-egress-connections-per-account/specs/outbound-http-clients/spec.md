## ADDED Requirements

### Requirement: Native HTTP connections are not shared between accounts

Every native HTTP request MUST identify the codex-lb account it acts for, or explicitly none. The native helper MUST
key its persistent client pool by that account, so requests for different accounts never share an upstream connection.
The helper MUST advertise `http_account_pools_v1`, and the Python adapter MUST require it before dispatch. Routed
requests MUST take the account from the route resolved for it; direct requests MUST pass the selected account.

#### Scenario: One account's connection fails

- **GIVEN** two accounts have HTTP turns in flight through the native helper
- **WHEN** the upstream connection carrying the first account's turns fails
- **THEN** only the first account's turns fail
- **AND** the second account's turns continue on their own connection

#### Scenario: Requests act for the same account

- **WHEN** several requests for one account use the same proxy, connect timeout and decode policy
- **THEN** they share that account's pooled connection, as the Codex client does

### Requirement: Native trust roots are loaded once per helper process

The native helper MUST load the platform trust roots once when it starts, before the handshake, and MUST build every
HTTP client and WebSocket TLS configuration from that store. Creating a client for a new account MUST NOT reload them.

#### Scenario: First request for a new account

- **WHEN** the helper builds a client for an account it has not served yet
- **THEN** it reuses the trust roots loaded at start, adding no root-loading time to that request
