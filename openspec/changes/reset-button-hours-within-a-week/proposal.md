# Show hours on the reset button within the last week

## Why
The reset button's expiry countdown showed days only from three days on, so a credit expiring in "6d" could be
almost a day further away than it reads.

## What Changes
- Reset credit and reset grant countdowns show days and hours from seven days left, and days only before that.
- Subscription ends and other expiries keep showing days only from three days on.

## Impact
- Affected specs: frontend-architecture
- Affected code: `frontend/src/utils/formatters.ts`
