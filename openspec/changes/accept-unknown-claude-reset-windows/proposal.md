## Why

Claude reset grants and claim answers name the quota windows they clear. We
accepted only the three names known today. A new window name from Anthropic
would have made the whole grant list unreadable, so automatic redemption and
the dashboard would lose the grants, and a successful claim would have been
recorded as an unknown outcome. sub2api and agent-lb accept any window name.

## What Changes

- Grant `clears` and claim `cleared` accept any non-empty window name up to
  64 characters.
- Reconciliation after a reset invalidates restrictions only for the windows
  the claim named, so unknown names affect nothing else.
- The dashboard already shows an unknown window by its raw name.

## Impact

- Affected spec: `claude-accounts`.
- No change to claim requests, idempotency or the automatic window.
