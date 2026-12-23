# Pause Antigravity checks until the account is verified

## Why

When Google asks for account verification, the quota check fails until the operator verifies the account. The proxy repeated the check every five minutes for days.

## What Changes

- After a verification challenge, the affected account check waits 24 hours before it runs again on its own.
- A manual refresh still checks at once. The account page says so.

## Impact

- Request routing is unchanged: a challenge on a request still pauses the account for 15 minutes.
- Affected spec: `antigravity-accounts`.
