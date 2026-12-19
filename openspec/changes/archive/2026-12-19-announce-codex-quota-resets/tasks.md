## 1. Backend

- [x] 1.1 Tables and migration for announcements and their per-account, per-window observations.
- [x] 1.2 Attribute surprise resets inside the tolerance to the open announcement and persist them without a webhook destination.
- [x] 1.3 Announcement states, API (read, save, remove) with permissions and audit entries.
- [x] 1.4 Weekly pace: accounts waiting for an announced reset expire, plan and restart at the announced time.
- [x] 1.5 Reference the announcement in `quota.reset` webhook payloads.

## 2. Dashboard

- [x] 2.1 Entry dialog in the "Coming up" header for users who may change operations.
- [x] 2.2 Announced row in "Coming up" replacing later rows of waiting accounts.
- [x] 2.3 Marker and countdown on account cards.
- [x] 2.4 Announced tick and relief line on the weekly pace runway.
- [x] 2.5 Observed marker on the account quota chart.

## 3. Validation

- [x] 3.1 Unit tests for the weekly pace with an announced reset.
- [x] 3.2 Integration tests: entry, validation, states, attribution without a webhook, scheduled and redeemed resets not counted, tolerance, removal, permissions.
- [x] 3.3 Frontend tests for the upcoming events, account card, pace card, quota chart marker and dialog.
- [x] 3.4 Ruff, format, type check, unit suite, targeted integration tests, frontend lint, typecheck and tests, strict OpenSpec validation.
