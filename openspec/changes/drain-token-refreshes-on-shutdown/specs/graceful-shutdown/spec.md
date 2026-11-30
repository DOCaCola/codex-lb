## ADDED Requirements

### Requirement: Shutdown persists dispatched token refreshes

Shutdown MUST wait, within the remaining drain deadline and before schedulers stop and database engines close, for every
dispatched Codex and Claude token refresh to settle, so a refresh token that upstream already rotated reaches the
database.

#### Scenario: Refresh is in flight when shutdown drains

- **WHEN** shutdown reaches the detached control-plane drain while a Codex or Claude refresh exchange is running
- **THEN** the drain waits for the refresh to persist its rotated credentials before reporting a clean pass

### Requirement: Closed admission starts no token refresh

After control-plane task admission closes, the service MUST NOT start a new token refresh exchange. A Codex refresh MUST
fail with the transient, unpenalized `refresh_claim_timeout`; a Claude refresh MUST fail with a 503
`claude_refresh_deferred` without claiming a refresh intent. A caller joining an already dispatched refresh MUST still
receive its result.

#### Scenario: Refresh is requested after admission closes

- **WHEN** an account needs a new refresh after control-plane task admission has closed
- **THEN** no token exchange starts and no refresh intent is recorded
- **AND** the caller receives the provider's transient refusal

### Requirement: Compose stop grace covers the shutdown window

Every Compose file shipped by the project MUST give the server a stop grace period that covers the default application
drain timeout, the owned launcher's 25-second cleanup bound and process exit.

#### Scenario: Operator stops the Compose service

- **WHEN** `docker compose` stops or recreates the server with the default drain timeout
- **THEN** Docker waits at least 65 seconds before sending SIGKILL
