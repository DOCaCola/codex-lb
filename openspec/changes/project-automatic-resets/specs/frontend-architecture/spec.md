## ADDED Requirements

### Requirement: Weekly pace with automatically redeemed resets

While automatic redemption and reset-credit polling are on, the Codex and Claude weekly pace SHALL treat every banked reset that will be redeemed automatically as a weekly reset of its account at the reset's expiry: the balance expires, the linear plan ends and the next window starts then. This MUST include resets that fall in a later window of the account. For Codex, only the first credit expiring on a UTC date counts, because only one is redeemed per date. For Claude, only grants that clear the seven-day window, do not require the account at its limit and are not outlasted by a cooldown count. Accounts that automatic redemption skips MUST be projected from their own resets. The earliest of the own, announced and automatic reset is the account's next reset.

The response SHALL list an automatic reset that is the account's next one among its reset events with the account and, when a recent burn rate is known, the quota that burn leaves unused on it. "Coming up" SHALL show it as its own row in place of the account's later return, reset and refill rows, and the runway timeline SHALL name it on its mark.

#### Scenario: Expiring credit before the own reset

- **GIVEN** automatic redemption is on and an account's reset credit expires in 93 hours, before its weekly reset in 109 hours
- **WHEN** the weekly pace is computed
- **THEN** the next relief is in 93 hours and the account's plan ends then

#### Scenario: Grant in a later window

- **GIVEN** a Claude account resets on its own in 10 hours and holds a full reset grant that expires in 50 hours
- **WHEN** the weekly pace is computed
- **THEN** the forecast refills the account at 10 hours and again at 50 hours

#### Scenario: Automatic redemption off

- **WHEN** automatic redemption or reset-credit polling is off
- **THEN** the pace uses every account's own and announced resets only

#### Scenario: Fable reset

- **WHEN** a Claude grant clears only the five-hour and Fable windows
- **THEN** it does not change the weekly pace
