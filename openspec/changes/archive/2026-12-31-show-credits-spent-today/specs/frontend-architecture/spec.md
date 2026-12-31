## ADDED Requirements

### Requirement: Dashboard overview reports credits spent today

The dashboard overview SHALL accept the start of the client's day as a timezone-aware instant within the last 25 hours
and SHALL reject any other value with a validation error. When it is given, each Codex account summary SHALL report as
`creditsSpentToday` the purchased credits spent since then. Without it, or without a recorded balance, the value SHALL
be null.

#### Scenario: Day start given
- **WHEN** the overview is requested with the start of the client's day
- **THEN** every Codex account with recorded balances reports `creditsSpentToday`

#### Scenario: Day start out of range
- **WHEN** the given day start is in the future, more than 25 hours ago or has no time zone
- **THEN** the request is rejected with a validation error

### Requirement: Credits spent are summed from balance drops

Credits spent SHALL be the sum of the drops between consecutive recorded balances. The first balance of the day SHALL
be compared with the newest one recorded in the 24 hours before the day began, if any. A rising balance SHALL NOT
offset spending. A drop between two readings that both have quota left in every window SHALL NOT count, because OpenAI
charges credits only once a window is used up.

#### Scenario: Top-up during the day
- **WHEN** an account spends 100 credits, receives 500 and spends 30 more on the same day
- **THEN** `creditsSpentToday` is 130

#### Scenario: Credits expire while quota is left
- **WHEN** the balance drops between two readings that both have quota left
- **THEN** the drop does not count as spent

### Requirement: Codex dashboard cards show credits spent today

The Codex card footer SHALL append `creditsSpentToday`, rounded to the whole credit, to its credits line when that is
at least one credit, and SHALL otherwise leave the line unchanged.

#### Scenario: Credits were spent today
- **WHEN** an account has `creditsBalance = 53041.09`, no included credits left and `creditsSpentToday = 3569.85`
- **THEN** the card footer shows `≈0 + 53,041 credits · 3,570 today`

#### Scenario: No credits were spent today
- **WHEN** an account has `creditsSpentToday = 0`
- **THEN** the card footer shows only the included and purchased credits
