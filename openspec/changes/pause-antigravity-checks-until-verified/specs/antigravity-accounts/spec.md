## ADDED Requirements

### Requirement: Antigravity checks pause after a verification challenge

When an account, catalog or quota check is answered with a verification-required response, the system SHALL wait 24 hours before it repeats that check on its own. A refresh requested by the operator SHALL run the check at once. The account's verification notice SHALL tell the operator about the pause and the manual refresh. The 15-minute request cooldown is unaffected.

#### Scenario: Quota check is challenged

- **WHEN** Google answers the quota check with a verification-required response
- **THEN** the scheduled refresh does not repeat it for 24 hours

#### Scenario: Operator verified the account

- **GIVEN** the quota check is paused after a challenge
- **WHEN** the operator refreshes the account and Google answers normally
- **THEN** the quota is updated and the verification notice disappears
