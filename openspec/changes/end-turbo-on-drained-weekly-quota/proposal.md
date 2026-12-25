## Why

An account whose weekly quota is used up can keep serving requests from its credits. Turbo stays on in that case and spends those credits at the Fast or Ultrafast rate.

## What Changes

- Turbo ends as soon as a usage reading shows the weekly quota used up, whether the reading comes from the usage poll or from a response. This does not depend on auto-off.
- Enabling turbo is refused until the weekly quota resets.
- A used-up 5h window does not end turbo.

## Impact

- Specs: `account-turbo-mode`
- Code: `app/modules/accounts/turbo.py`, `app/modules/usage/repository.py`, accounts API, turbo settings card. No schema change.
