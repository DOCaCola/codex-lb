## ADDED Requirements

### Requirement: Accounts list sorts by subscription end

The providers table SHALL offer sort modes for subscription end soonest-first and latest-first. They SHALL order each provider group by the account's upcoming subscription end. Accounts without an end date, or whose end has passed, SHALL sort after dated accounts in both directions.

#### Scenario: Soonest subscription end sorts first

- **WHEN** the user selects the subscription end soonest-first sort
- **THEN** the account whose subscription ends first leads its provider group
- **AND** accounts without an upcoming end sort after it
