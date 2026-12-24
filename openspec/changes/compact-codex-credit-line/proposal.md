# Compact Codex credit line

## Why

Writing out "included" and "purchased" made the dashboard card footer two lines
tall. The operator wants the short line back.

## What Changes

- Show both credit values on one line, `≈54,300 + 56,611 credits`. The `≈`
  still marks the estimate, and the tooltip explains both values.

## Impact

- Affected specs: `frontend-architecture`.
- Affected code: dashboard account card footer and its skeleton.
