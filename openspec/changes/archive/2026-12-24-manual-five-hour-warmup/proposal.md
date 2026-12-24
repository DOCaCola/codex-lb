## Why

An account's 5h window only starts counting down with its first request. Operators who want that countdown to run
before they need the account can only wait for traffic or opt it in to automatic staggered warm-up.

## What Changes

- Codex and Claude accounts whose 5h countdown is not running show a **Start 5h window** button on their account page.
- The button sends one request with the prompt configured for automatic warm-up. Codex accounts also use the
  configured model; Claude accounts use their cheapest priced enabled model, because the configured one names a Codex
  model.
- The request works with automatic warm-up off, and is logged as warm-up traffic and audited.

Automatic warm-up is unchanged and there are no new settings.

## Impact

- Affected specs: `usage-refresh-policy`, `claude-accounts`, `frontend-architecture`
- Affected code: limit warm-up service, account and Claude account APIs, Providers account pages
- Antigravity accounts are left out: they report a separate 5h window per model family.
