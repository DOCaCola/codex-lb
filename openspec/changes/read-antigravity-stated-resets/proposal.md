## Why

Cloud Code sometimes states an Antigravity quota reset only in words:
"Individual quota reached. Resets in 1h19m6s.", either as the message or in a
`google.rpc.LocalizedMessage` detail behind a generic "Resource exhausted"
(CLIProxyAPI #8891, fix 60be7d9). The classifier read only ErrorInfo,
RetryInfo, the main message and `Retry-After`. The first form became quota
without a reset time; the second, with no quota wording in the main message,
became a short rate limit that kept retrying a spent account.

## What Changes

- LocalizedMessage text counts as Google's wording of the rejection for quota
  and transient-limit detection.
- "Resets in <duration>" in that wording sets the reset of a quota rejection
  when no structured reset is present, and serves as the retry delay when
  RetryInfo is absent, outranking a shorter `Retry-After`.
- A stated reset explains a `RESOURCE_EXHAUSTED`, so it is no longer an
  unexplained 429.

## Impact

- Affected spec: `antigravity-accounts`.
