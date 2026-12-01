# Add turbo mode for Codex accounts

## Why

Operators want to temporarily spend a Codex account's quota faster, for
example shortly before a weekly reset, by sending every request on that
account with the Fast (priority) or Ultrafast service tier. Today the tier is
chosen only by the client or an API key's enforced tier.

## What Changes

- Add per-account turbo state: start time, "use Ultrafast where available",
  and "turn off at next reset" (both default on).
- After account selection, requests on a turbo account are sent with
  Ultrafast when enabled and the account's catalog offers it for the model,
  otherwise with priority when offered, otherwise with the client's tier.
  An API key's enforced service tier takes precedence. Failover to another
  account restores the client's original tier.
- Any detected weekly reset (scheduled, unexpected or redeemed) ends turbo
  when auto-off is set. Reset detection keeps its baselines even while the
  quota webhook is disabled.
- Turbo and "Prohibit fast mode" are mutually exclusive: enabling turbo while
  prohibited is rejected, and prohibiting fast mode cancels turbo everywhere.
- Dashboard cards show an animated turbo badge with a cancel action; the
  account settings tab gets a Turbo mode card.

## Impact

- New spec: `account-turbo-mode`.
- Database: three new `accounts` columns (migration `20261201_000000`).
- API: `PUT /api/accounts/{id}/turbo`; account summaries gain turbo fields.
- Request logs record the tier actually sent upstream.
- Ultrafast is priced at the standard rate, unchanged by this change.
