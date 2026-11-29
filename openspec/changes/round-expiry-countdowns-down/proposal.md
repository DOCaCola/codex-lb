## Why

The account page showed a subscription ending in 3 days 18 hours as "in 4 days" while the dashboard card showed "3d".
The subscription-end panel, API key expiry, pending invite expiry and access-token validity used a separate helper that
rounded every unit up, so they overstated the time left by up to a whole day.

## What Changes

- These expiry texts use the shared countdown rule as expiries: rounded down, days alone from three days left, days and
  hours from one day, hours and minutes below one day.
- The rounding-up helper and its now unused translation string are removed.

## Impact

- Spec: `frontend-architecture`.
- Code: `frontend/src/utils/formatters.ts`, `frontend/src/features/accounts/components/account-subscription-end-panel.tsx`.
