## MODIFIED Requirements

### Requirement: Antigravity routing and stickiness
Antigravity pools SHALL contain only Antigravity accounts. Eligibility MUST require an enabled account in ready credential state without ban, reauth or misconfiguration hold, a catalog entry for the requested family, and no exhausted window or cooldown for its quota family. Selection SHALL use the shared routing strategy with the family's binding window. A conversation SHALL stay on its account unless that account becomes ineligible. A Codex fork without an account of its own SHALL start on the account its declared source thread uses, when that account is eligible, without changing the source thread's account.

#### Scenario: Sticky conversation
- **WHEN** a conversation's previous turn used an eligible account
- **THEN** the next turn uses the same account even if another account ranks higher

#### Scenario: Fork of a running conversation
- **WHEN** a new Codex thread declares `forked_from_thread_id` and that thread's account is eligible
- **THEN** the fork's first turn uses the same account
