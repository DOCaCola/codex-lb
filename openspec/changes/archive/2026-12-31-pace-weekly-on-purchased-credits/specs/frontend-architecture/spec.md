## ADDED Requirements

### Requirement: Purchased credits in the weekly pace

The Codex weekly pace SHALL treat an account as running on purchased credits when its weekly or 5-hour quota is used
up, its credit policy is `spend` and it has a positive or unlimited balance. The response SHALL report the sum of those
balances as `purchasedCredits`, or null without such an account. With an unlimited balance it SHALL report null and set
`purchasedCreditsUnlimited`.

#### Scenario: Account with quota left
- **WHEN** an account has quota left in every window and holds purchased credits
- **THEN** its balance is not counted in `purchasedCredits` or the depletion ETA

#### Scenario: Credit policy forbids spending
- **WHEN** an account has used up its weekly quota and its credit policy is `never`
- **THEN** its balance is not counted and the account is saturated

### Requirement: Weekly pace burn includes purchased credits

The recent and the forecast burn rate SHALL include the purchased credits the included accounts spent in the trailing
three hours, summed from balance drops. An account running on a limited purchased balance SHALL NOT count as saturated,
because its balance shows its demand.

#### Scenario: Weekly quota used up while credits are spent
- **WHEN** the only account is at 100% weekly usage and spent 3,000 purchased credits in the last three hours
- **THEN** the burn rate is 1,000 credits per hour
- **AND** demand is not labeled as a floor

### Requirement: Weekly pace runway on purchased credits

The depletion ETA, forecast and verdict SHALL count the balances of accounts running on purchased credits. The
projection SHALL spend quota first, keep unspent purchased credits across resets and drop them when the account's
subscription ends. Headroom, the linear schedule and lapsing credits SHALL describe the weekly quota alone.

#### Scenario: Credits run out before the reset
- **WHEN** the only account has no weekly quota left, runs on 30,000 purchased credits, burns 1,000 per hour and resets in 100 hours
- **THEN** the depletion ETA is 30 hours and the verdict is `runs_dry`

#### Scenario: Unlimited credits
- **WHEN** an account runs on unlimited credits
- **THEN** there is no depletion ETA

### Requirement: Weekly pace card shows purchased credits

The weekly pace card SHALL show `purchasedCredits` next to the weekly quota left while an account runs on purchased
credits.

#### Scenario: Card shows both balances
- **WHEN** 2,800 credits of weekly quota are left and accounts run on 91,200 purchased credits
- **THEN** the card shows `2.8K + 91.2K credits left`
