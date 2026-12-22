## MODIFIED Requirements

### Requirement: Reset actions display a single-unit expiry countdown

Every "Reset" button SHALL display a small countdown label of the soonest-expiring credit's expiry, formatted with the
countdown rule for reset credits: days only above seven days left, days and hours from seven days down to one day, hours
and minutes below one day, minutes below one hour, and `"now"` for durations under one minute. The label SHALL render in
the destructive/red color when the remaining duration is strictly less than 7 days, and in the default muted color
otherwise.

#### Scenario: Days format for duration at or above one day
- **WHEN** a Reset button renders for a credit whose `expires_at` is 12 days away
- **THEN** the countdown label reads `12d`
- **AND** the label uses the default muted color

#### Scenario: Red color under seven days
- **WHEN** a Reset button renders for a credit whose `expires_at` is 6 days 6 hours away
- **THEN** the countdown label reads `6d 6h`
- **AND** the label uses the destructive/red color

#### Scenario: Hours and minutes use the smaller unit
- **WHEN** a Reset button renders for a credit whose `expires_at` is 13 hours away
- **THEN** the countdown label reads `13h 0m`
- **AND** the label uses the destructive/red color

#### Scenario: Sub-minute duration shows now
- **WHEN** a Reset button renders for a credit whose `expires_at` is 30 seconds away
- **THEN** the countdown label reads `now`
- **AND** the label uses the destructive/red color

### Requirement: Countdowns coarsen with the time left

Every reset and expiry countdown SHALL round down and show at least one minute. It SHALL show minutes only below one
hour, hours and minutes below one day, also when the minutes are zero, and days and hours from one day on, also when
the hours are zero. Cooldowns, the 5-hour, weekly and API key limit windows coming back, SHALL keep days and hours
however far away. A subscription end and other expiries SHALL show days only from three days left. A reset credit or
reset grant running out SHALL show days only above seven days left. Elapsed durations, such as a conversation's Lasted
value, are not countdowns.

#### Scenario: Three days or more
- **WHEN** a weekly quota resets in 6 days 13 hours
- **THEN** its countdown reads `in 6d 13h`
- **WHEN** a subscription ends in 6 days 13 hours
- **THEN** its countdown reads `in 6d`

#### Scenario: Reset credit around seven days
- **WHEN** a reset credit expires in exactly 7 days
- **THEN** its countdown reads `7d 0h`
- **WHEN** a reset credit expires in 7 days 5 hours
- **THEN** its countdown reads `7d`

#### Scenario: Between one and three days
- **WHEN** a quota resets in 2 days 23 hours
- **THEN** its countdown reads `in 2d 23h`

#### Scenario: Below one day
- **WHEN** a quota resets in exactly 7 hours
- **THEN** its countdown reads `in 7h 0m`

#### Scenario: Below one hour
- **WHEN** a quota resets in 42 minutes
- **THEN** its countdown reads `in 42m`
