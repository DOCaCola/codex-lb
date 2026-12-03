# Calibrate Codex plan capacity to OpenAI's Plus multiples

## Why

Absolute plan capacity drives capacity-weighted routing, remaining-credit
displays and the Codex weekly pace, including its Pro-unit conversion. The
table still carried the pre-October estimates: Pro 100 at 5x and Pro 200 at
about 6.67x Plus, with no value for Pro 500 or Business Premium. After the
2026-10-29 Pro changes, OpenAI staff stated the Pro tiers as 10x, 20x and 50x
Plus, and Business Premium as 5x Standard. A Pro 500 or Business Premium
account therefore had no capacity at all.

## What Changes

- Set Pro 100, Pro 200 and Pro 500 capacity to 10x, 20x and 50x the Plus
  values, for both the primary and the secondary window.
- Recognize `self_serve_business_prolite` (Business Premium) as an account
  plan with 5x Plus capacity.
- Plus, Business Standard, Edu, Free and Enterprise values are unchanged.

## Impact

- Affected specs: `usage-refresh-policy`.
- Affected code: plan capacity table and account plan types.
- Mixed Plus and Pro pools route more traffic to Pro accounts, and Pro
  credit totals and the Codex Pro unit triple.
