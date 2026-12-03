## MODIFIED Requirements

### Requirement: Usage capacity recognizes upstream ChatGPT plan types

The system MUST recognize account plan types returned by upstream ChatGPT auth and usage payloads when calculating absolute usage capacity, while preserving the stored plan type value for display and request-log context. Pro and Business Premium capacities MUST be the following multiples of the Plus capacity (`225.0` primary, `7560.0` secondary) in both windows: `prolite` (Pro 100) 10x, `pro` (Pro 200) 20x, `promax` (Pro 500) 50x and `self_serve_business_prolite` (Business Premium) 5x.

#### Scenario: Pro Lite account contributes aggregate remaining credits

- **GIVEN** an active account whose stored `plan_type` is `prolite`
- **AND** its latest primary and secondary usage rows report `used_percent` below 100
- **WHEN** the system builds usage window summaries or per-account remaining credit values
- **THEN** the account contributes `2250.0` primary capacity and `75600.0` secondary capacity
- **AND** the computed remaining credits are non-zero according to the reported usage percent

#### Scenario: Pro tiers and Business Premium scale from Plus

- **GIVEN** accounts whose stored `plan_type` values are `pro`, `promax` and `self_serve_business_prolite`
- **WHEN** the system resolves their secondary capacity
- **THEN** they contribute `151200.0`, `378000.0` and `37800.0` credits respectively
