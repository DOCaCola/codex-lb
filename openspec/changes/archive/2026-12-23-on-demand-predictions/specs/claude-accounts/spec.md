## ADDED Requirements

### Requirement: Forked Codex threads start on their source's Claude account
A Codex thread that declares `forked_from_thread_id` and has neither an account of its own nor signed thinking that names a preferred account SHALL prefer the Claude account its source thread uses for the same client and model. The preference MUST NOT override permissions, eligibility or a required owner, and MUST NOT change the source thread's account.

#### Scenario: Prediction in a chat that moved accounts
- **WHEN** a prediction fork's first turn declares a source thread that has moved to another eligible account
- **THEN** the fork uses that account and the source thread's account is unchanged

#### Scenario: Source account unavailable
- **WHEN** the source thread's account is paused
- **THEN** the fork is served by another eligible account
