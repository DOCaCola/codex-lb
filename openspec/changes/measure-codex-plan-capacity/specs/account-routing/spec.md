## MODIFIED Requirements

### Requirement: Reserve presentation follows effective quota windows

Account summaries and reserve editors MUST expose the quota windows selected by policy evaluation, including fresh weekly-primary telemetry superseding older monthly telemetry. Dashboard primary quota constrained by a weekly reserve MUST classify the reserve-caused reduction as reserved, while provider-consumed quota remains consumed.

#### Scenario: Weekly usage supersedes old monthly telemetry

- **WHEN** fresh weekly-primary telemetry supersedes an old monthly row and reaches the weekly policy limit
- **THEN** the summary and editor expose the weekly usage and effective weekly threshold responsible for the block

#### Scenario: Weekly reserve constrains unused primary quota

- **WHEN** an unused Plus account has primary capacity 445, weekly capacity 2800, and a weekly maximum of 1 percent
- **THEN** the primary donut shows 28 usable credits, 417 reserved credits, and zero consumed credits
