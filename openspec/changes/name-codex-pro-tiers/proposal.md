# Name Codex Pro tiers and recognize Pro 500

## Why

OpenAI reports three Pro plan IDs: `prolite`, `pro` and `promax`. The Codex
client shows them as Pro 100, Pro 200 and Pro 500. The dashboard capitalized
the raw ID instead, so Pro 200 accounts read "Pro" and Pro 100 read
"Prolite". `promax` was not a recognized account plan at all: a Pro 200
account upgraded to Pro 500 had its usage refresh rejected as an identity
mismatch, and the account no longer matched Pro-gated models.

## What Changes

- Show Codex plans with the Codex client's names on dashboard cards,
  provider pages, account pickers and request logs. Searching matches either
  the plan ID or its name.
- Recognize `promax` as an account plan that is Pro-equivalent for model
  eligibility, like `prolite`.
- Give `promax` its own plan badge colors.

## Impact

- Affected specs: `usage-refresh-policy`, `frontend-architecture`.
- Affected code: plan types, Codex plan labels and plan badge colors.
- Absolute capacity for `promax` is not defined here; plan capacities are
  reviewed separately.
