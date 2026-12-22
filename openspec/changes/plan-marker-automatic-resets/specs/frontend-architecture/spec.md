## ADDED Requirements

### Requirement: Planned marker with automatically redeemed resets

Codex and Claude account responses SHALL report when automatic redemption next resets the account's weekly window, by the
same rule as the weekly pace, and null while automatic redemption or reset-credit polling is off or no banked reset will
be spent. The planned marker on an account's weekly bar SHALL plan from the start of the window to the earliest of the
own, announced and automatic reset still ahead. The bar's countdown SHALL keep naming the account's own reset.

#### Scenario: Automatic reset before the own reset
- **GIVEN** an account's week began 84 hours ago and resets on its own in 84 hours
- **WHEN** a banked reset will be redeemed automatically in 30 hours
- **THEN** the marker stands at 26% remaining instead of 50%

#### Scenario: Automatic redemption off
- **WHEN** automatic redemption is off
- **THEN** the response reports no automatic reset and the marker plans up to the account's own reset
