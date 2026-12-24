## ADDED Requirements

### Requirement: Codex plan credits are presented as estimates

The dashboard SHALL label Codex usage and weekly-pace credit totals as estimated. The weekly pace SHALL come from the server; the browser MUST NOT calculate one from account summaries.

#### Scenario: Codex credit panels are labelled

- **WHEN** the Codex usage or weekly pace panel renders
- **THEN** its subtitle reads `Codex · estimated credits`

#### Scenario: Server withholds the weekly pace

- **WHEN** neither the overview nor the projections response contains a Codex weekly pace
- **THEN** the dashboard shows no weekly pace, even when accounts carry weekly credit values

## MODIFIED Requirements

### Requirement: Dashboard provider cards share one presentation layout

Codex, Claude, Antigravity and OpenRouter dashboard cards SHALL use one card: identity with provider logo, account
colour, plan badge and today's cost, then the account's limits with the weekly window first and one row per window the
account has, then a bottom group pinned to the card's bottom edge. The bottom group SHALL contain the provider footer
and then a status-strip slot. Every Codex card SHALL render its footer with included and purchased credits, also
when both are zero, and SHALL show the reset-credit button in that footer whenever reset credits are available,
whether or not the account is limited. The status-strip slot SHALL be reserved on every card and SHALL hold the status
strip only when the account needs attention; the strip's remedy SHALL be Re-auth or Resume. Footer, reset-credit
button and strip therefore sit at the same positions whether or not a card shows a notice. Provider units, unknown or
stale observations, privacy behaviour and action permissions SHALL be preserved without fabricating unsupported
metrics.

#### Scenario: Mixed providers retain their semantics
- **WHEN** Codex, Claude, Antigravity and OpenRouter cards appear together
- **THEN** they share the card layout
- **AND** quota percentages, dollar balances, privacy and actions retain their provider-specific meanings

#### Scenario: Weekly-only account
- **WHEN** an account has only a weekly limit
- **THEN** its card shows no 5h row

#### Scenario: Healthy account has no strip
- **WHEN** an account is active with no notice
- **THEN** its card shows no status strip
- **AND** its status-strip slot stays reserved

#### Scenario: Footer and reset button do not move with a notice
- **WHEN** one Codex card shows a weekly-limit notice and another shows none, and both have reset credits
- **THEN** both show their credits footer and reset-credit button at the same position
- **AND** the weekly-limit strip contains no reset-credit button

#### Scenario: Zero credits still render the footer
- **WHEN** a Codex card has no included or purchased credits left
- **THEN** its footer shows `≈0 included` above `0 purchased`

#### Scenario: Optional email does not shift quotas
- **WHEN** one Codex card has an additional email description and another provider card does not
- **THEN** their limit rows begin at the same vertical position within that row

#### Scenario: Card quotas remain consistent on mobile
- **WHEN** Codex and Claude cards each have two quota windows at a narrow viewport
- **THEN** both render the same limit rows without horizontal document overflow

### Requirement: Codex dashboard cards show subscription and purchased credits

Account summary responses SHALL expose nullable upstream purchased-credit metadata as `creditsHas`,
`creditsUnlimited`, and `creditsBalance`, alongside calculated remaining subscription credits for each available
quota window. The Codex card footer MUST present remaining subscription credits and purchased credits on two labelled
lines, subscription first, and MUST NOT use one as a fallback replacement for the other. The subscription value is an
estimate: it SHALL be labelled `included`, prefixed with `≈` and rounded to three significant digits. The purchased
value is the balance OpenAI reports and SHALL be labelled `purchased` and shown to the whole credit. When
`creditsUnlimited` is true, the purchased value SHALL render `Unlimited`. The subscription value SHALL select remaining
credits with the following precedence: monthly credits for monthly-only accounts; secondary credits for weekly-only
accounts; otherwise secondary credits when available, falling back to primary credits.

#### Scenario: Zero purchased balance does not hide subscription quota
- **WHEN** an account summary has `creditsBalance = 0.0`
- **AND** `remainingCreditsSecondary = 54312.0`
- **THEN** the card footer shows `≈54,300 included` above `0 purchased`

#### Scenario: Unlimited applies only to purchased credits
- **WHEN** an account summary has `creditsUnlimited = true`
- **THEN** the purchased value shows `Unlimited`
- **AND** the subscription value still shows its own remaining quota
