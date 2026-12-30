## Why

When the usage check learned that an account's access token was revoked or
invalidated, it stored a freeform reason such as `Usage API error: HTTP 401 - ...`.
Routing recognizes a dead token by its canonical reason, so the account stayed
selectable and requests kept failing on it until one of them hit the rejection
itself. Upstream PR #2877 fixes this.

## What Changes

- A recognized permanent-failure code from the usage check stores the canonical
  reason for that code, as the proxy and token-refresh paths already do.
- If that reason proves the access token unusable, the account leaves routing
  immediately. Errors that only affect the session or refresh credential keep
  the account routable, as before.
- Errors without a recognized code keep their freeform reason.

## Impact

- `app/modules/usage/updater.py`.
- Tests: `tests/unit/test_usage_updater.py`.
- The dashboard shows the canonical reason instead of the raw usage error for
  these accounts; the raw message stays in the log.
