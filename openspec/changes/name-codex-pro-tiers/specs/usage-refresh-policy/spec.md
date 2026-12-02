## ADDED Requirements

### Requirement: Pro 500 accounts are recognized Pro-tier accounts

The system MUST recognize the upstream `promax` plan as a supported account plan and MUST treat it as Pro-equivalent when evaluating model registry plan eligibility, while preserving the stored `promax` value for display and request-log context. A workspace-less usage refresh that reports a change between `prolite`, `pro` and `promax` MUST be persisted as a plan change.

#### Scenario: Pro 200 account upgrades to Pro 500

- **GIVEN** a workspace-less account whose stored `plan_type` is `pro`
- **WHEN** a usage refresh reports `plan_type` `promax`
- **THEN** the usage sample is written
- **AND** the stored `plan_type` becomes `promax`

#### Scenario: Pro 500 account is eligible for a Pro-gated model

- **GIVEN** an active account whose stored `plan_type` is `promax`
- **AND** the requested model is allowed for `pro` accounts by the model registry
- **WHEN** proxy account selection evaluates eligible accounts for the requested model
- **THEN** the Pro 500 account remains eligible for selection
