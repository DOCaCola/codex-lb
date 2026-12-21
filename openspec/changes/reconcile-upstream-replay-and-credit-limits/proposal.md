## Why

The upstream replay and credit fixes intersect with fork-owned history, provider costs and newer Codex models.

## What Changes

- Integrate the six commits through 727d4f7a5. Preserve the fork's full fallback history and connection ownership.
- Join the two published migration histories and extend credit pricing to the newer Codex text models.

## Capabilities

### Modified Capabilities

- `api-keys` preserves provider-specific accounting alongside credit limits.
- `responses-api-compat` distinguishes client and proxy anchors.

## Impact

Proxy, API-key limits, account status cache, Codex version and Alembic. Stop writers and drain credit reservations before upgrading.
