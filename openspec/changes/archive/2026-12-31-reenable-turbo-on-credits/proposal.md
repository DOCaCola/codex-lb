## Why

Turbo ends when an account's weekly quota runs out, so it does not move on to credits by itself. It then could not be enabled again until the reset, even when the account had credits the operator wanted to spend at the faster tier. Every further reading at 100% also ended turbo again.

## What Changes

- Turbo can be enabled while the weekly quota is used up if the account has credits it may spend. Without such credits it is still refused with `weekly_quota_drained`.
- Turbo enabled in that state stays on. It ends when cancelled, at a reset with auto-off, or when the weekly quota of a later window runs out.
- The turbo settings card says that turbo spends credits while the weekly quota is used up.

## Impact

- Specs: `account-turbo-mode`
- Code: `app/modules/accounts/turbo.py`, `app/modules/accounts/service.py`, turbo settings card, documentation. No schema change.
