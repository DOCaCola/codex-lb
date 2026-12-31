## Why

Signing in again on a paused Codex account, or importing its `auth.json` again, made the account active. An operator who refreshed the credentials of an account they had taken out of use put it back into routing without asking for it.

## What Changes

- Replacing an account's credentials keeps an operator's pause. The new credentials, plan and identity are stored as before.
- Pauses set by the service itself, for a missing proxy or a pending bundle validation, still end with new credentials, as do the re-authentication, deactivation and quota states.
- An import that would wait for a proxy leaves an operator's pause unchanged, so binding a proxy later does not resume the account.

## Impact

- Specs: `account-identity`
- Code: `app/modules/accounts/repository.py`, `app/modules/accounts/service.py`, `app/modules/oauth/service.py`. No schema change.
