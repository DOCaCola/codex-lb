## ADDED Requirements

### Requirement: Expiry texts use the rounded-down countdown rule
Relative "ends in" and "expires in" texts for subscription ends, API keys, pending invites and access tokens SHALL use the
expiry countdown rule shared with the dashboard, rounding down, so every view shows the same remaining time.

#### Scenario: Subscription end several days away
- **WHEN** an account's subscription ends in 3 days 18 hours
- **THEN** both the dashboard card and the account page show `3d`

#### Scenario: Invite expiring within a day
- **WHEN** a pending invite expires in 23 hours 59 minutes
- **THEN** its expiry reads `in 23h 59m`, not `in 1d`
