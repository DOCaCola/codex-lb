## ADDED Requirements

### Requirement: Credential replacement keeps an operator's pause

When reauthentication or an auth import replaces the credentials of an account
that an operator paused, the service SHALL store the new credentials and SHALL
leave the account paused and out of routing until the operator resumes it.

Any other state SHALL be replaced by the state of the new credentials,
including a pause the service set itself, which carries a reason. An import that
requires a proxy MUST NOT turn an operator's pause into one that ends when a
proxy is bound.

#### Scenario: Sign in again on a paused account
- **GIVEN** an operator paused an account
- **WHEN** the operator signs in to that account again
- **THEN** the new credentials are stored
- **AND** the account stays paused and receives no requests

#### Scenario: Import a paused account while proxy routing requires a proxy
- **GIVEN** an operator paused an account that has no proxy
- **WHEN** its auth.json is imported again and a proxy is bound afterwards
- **THEN** the account stays paused

#### Scenario: Sign in again on an account that needs it
- **GIVEN** an account is `reauth_required`, deactivated or paused by the service
- **WHEN** the operator signs in to that account again
- **THEN** the account is active
