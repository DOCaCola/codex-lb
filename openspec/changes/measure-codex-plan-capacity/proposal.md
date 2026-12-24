# Measure Codex plan capacity

## Why

Plan sizes were fixed numbers without a documented source. The weekly Plus size
(7,560) equals the 5-hour size (225) times the 33.6 five-hour windows in a week,
so it appears to describe unlimited 5-hour use rather than the weekly limit.
Measured from logged usage on GPT-6.3 Astra, a Plus account has about 445
credits per 5 hours and about 2,800 a week, so the dashboard overstated weekly
credits about 2.7 times and understated 5-hour credits about 2 times.

The dashboard also added these estimates to the purchased balance OpenAI
reports as if both were facts, and kept a second weekly-pace model in the
browser with its own outdated Pro size.

## What Changes

- Set the Plus capacity to 445 credits per 5 hours and 2,800 a week, measured
  separately, and derive every other plan from it by a multiple.
- Keep the existing multiples between plans, so weekly routing weights do not
  change.
- Show included credits as a rounded estimate next to the reported purchased
  balance, and label Codex credit totals as estimated.
- Remove the browser's weekly-pace model; the server's result is the only one.

## Impact

- Affected specs: `usage-refresh-policy`, `frontend-architecture`,
  `account-routing`.
- Affected code: plan capacity table, dashboard credit labels and weekly pace.
- Credit amounts in `/v1/usage`, pooled API-key usage and the dashboard change
  scale. A nearly exhausted weekly window now caps the 5-hour ring in credits
  that match the real limits.
- The value of an allowance depends on the model, so these stay estimates.
