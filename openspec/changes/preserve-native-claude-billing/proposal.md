## Why

Claude Code can send a reduced billing block through a custom base URL. A client signature in a full block describes the original serialized request. Re-encoding the request or changing account metadata can invalidate it. Streamed native completions also need to be recorded before the next request can reference them.

## What Changes

- Carry the original bytes for signed native Messages and counting requests through account selection and final body validation.
- Preserve reduced native billing blocks and caller-owned prompt metadata. Keep gateway-translated requests on their existing provenance path.
- Negotiate capabilities from the outgoing body and validate diagnostic predecessors within the serving identity and client branch.
- Exclude volatile billing fields from the diagnostic system-prompt comparison.

## Impact

A signed request requiring a rewrite receives an HTTP 400 before inference. Native diagnostic references expire after one hour and are scoped to this process.
