## 1. Reset history

- [x] 1.1 Table and migration for detected resets, with the former announcement observations moved into it.
- [x] 1.2 Record every detected reset with its kind and usage before and after, independent of webhook delivery.
- [x] 1.3 A redemption claims the first drop of each window after it, also when the drop shows late.
- [x] 1.4 API for an account's reset history.

## 2. Announcements with an open time

- [x] 2.1 Optional time: matching from the post time, projections unchanged without a time.
- [x] 2.2 Confirmation state and its extended matching window.
- [x] 2.3 Several open announcements, the oldest one current.

## 3. Tracker feeds

- [x] 3.1 Parsers for TokenUsage, Codex Reset and NextReset. Banked grants are ignored.
- [x] 3.2 Entries keyed by X post, opened only for a pending reset, derived from the reports.
- [x] 3.3 Operator saves and removals win over the trackers.
- [x] 3.4 Leader-only scheduler with per-tracker interval, conditional requests and status.
- [x] 3.5 Settings API and switches per tracker.

## 4. Dashboard

- [x] 4.1 "Coming up" row for each state, with the trackers named and an untimed entry grouped apart.
- [x] 4.2 Entry dialog with "time not known yet" and the trackers' latest reports.
- [x] 4.3 Account cards: waiting marker without a countdown once the reset is rolling out.
- [x] 4.4 Announcement chip on the weekly pace card.
- [x] 4.5 Reset history card and kind-coloured chart markers on the account page.
- [x] 4.6 Tracker switches in the notification settings.

## 5. Validation

- [x] 5.1 Integration tests for history, redemption, open time, confirmation, feeds and settings.
- [x] 5.2 Unit tests for the three feed parsers.
- [x] 5.3 Frontend tests for every state, the dialog, the history, the chart markers and the settings.
- [x] 5.4 Screenshot scenes for the announced states, the reset history and the tracker settings.
- [x] 5.5 Ruff, format, type check, unit suite, targeted integration tests, frontend lint, typecheck and tests, strict OpenSpec validation.

