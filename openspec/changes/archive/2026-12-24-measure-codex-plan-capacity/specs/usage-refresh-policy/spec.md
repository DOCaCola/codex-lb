## MODIFIED Requirements

### Requirement: Usage capacity recognizes upstream ChatGPT plan types

The system MUST recognize account plan types returned by upstream ChatGPT auth and usage payloads when calculating absolute usage capacity, while preserving the stored plan type value for display and request-log context. Absolute capacities are estimates measured from logged usage. The Plus capacity MUST be `445.0` primary and `2800.0` secondary credits, set independently for each window. Pro and Business Premium capacities MUST be the following multiples of the Plus capacity in both windows: `prolite` (Pro 100) 10x, `pro` (Pro 200) 20x, `promax` (Pro 500) 50x and `self_serve_business_prolite` (Business Premium) 5x.

#### Scenario: Pro Lite account contributes aggregate remaining credits

- **GIVEN** an active account whose stored `plan_type` is `prolite`
- **AND** its latest primary and secondary usage rows report `used_percent` below 100
- **WHEN** the system builds usage window summaries or per-account remaining credit values
- **THEN** the account contributes `4450.0` primary capacity and `28000.0` secondary capacity
- **AND** the computed remaining credits are non-zero according to the reported usage percent

#### Scenario: Pro tiers and Business Premium scale from Plus

- **GIVEN** accounts whose stored `plan_type` values are `pro`, `promax` and `self_serve_business_prolite`
- **WHEN** the system resolves their secondary capacity
- **THEN** they contribute `56000.0`, `140000.0` and `14000.0` credits respectively
