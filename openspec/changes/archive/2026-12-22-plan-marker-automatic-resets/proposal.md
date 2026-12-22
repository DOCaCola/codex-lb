# Planned marker with automatic resets

## Why
The weekly pace plans each account up to the banked reset that is redeemed automatically before it expires. The planned
marker on the account's weekly bar still planned up to the account's own reset, so both disagreed.

## What Changes
- Codex and Claude account responses report when automatic redemption next resets the account.
- The planned marker on weekly bars ends its plan at that time when it comes before the account's own reset.

## Impact
- Affected specs: frontend-architecture
- Affected code: `app/modules/accounts`, `app/modules/claude`, `frontend/src/features/accounts/provider-summary.ts`
