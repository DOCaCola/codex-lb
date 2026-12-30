## ADDED Requirements

### Requirement: Usage refresh records canonical permanent-failure reasons

When usage refresh changes an account's status because of a recognized permanent-failure code, it MUST persist the
canonical reason defined for that code, so that routing evaluates the account as it does for the same code from a
proxied request. A status change without a recognized code MUST keep a reason describing the usage error.

#### Scenario: Recognized code

- **WHEN** usage refresh receives HTTP `402` with error code `deactivated_workspace`
- **THEN** the account is marked `deactivated` with the canonical `deactivated_workspace` reason

#### Scenario: Deactivation message without a code

- **WHEN** usage refresh receives an explicit account-deactivation message without a recognized code
- **THEN** the account is marked `deactivated` with a reason describing the usage error

### Requirement: Usage refresh stops routing on unusable access tokens

When the canonical reason recorded by usage refresh proves the stored access token unusable, the account MUST be
marked routing-unavailable immediately. A `reauth_required` account whose reason does not prove that MUST remain
subject to the ordinary request-routability rules.

#### Scenario: Usage check reports a revoked token

- **GIVEN** an active account with an unexpired access token
- **WHEN** usage refresh receives HTTP `401` with error code `token_revoked`
- **THEN** the account is marked `reauth_required` with the canonical `token_revoked` reason
- **AND** the account is marked routing-unavailable

#### Scenario: Usage check reports a terminated session

- **WHEN** usage refresh receives HTTP `401` with error code `app_session_terminated`
- **THEN** the account is marked `reauth_required` with the canonical reason
- **AND** the status change does not mark the account routing-unavailable
