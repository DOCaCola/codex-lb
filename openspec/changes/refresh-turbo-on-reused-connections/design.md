## Decisions

The routing snapshot already carries live account restrictions across replicas. Extend its existing query with the Turbo fields. Publish local changes after commit and preserve updates made during a refresh. Continue using the selected account and the existing per-request stamp for both transports.

Keep the upstream handshake intact across tier changes. New connections receive the current hint. Existing connections receive the current service tier in the request body. This preserves WS-only anchors and avoids resending long histories. An upstream default tier echo cannot establish actual scheduling.

## Verification

Capture outbound frames before and after toggles on a single connection for both effort modes. Check reset and prohibition, accounting, cache refresh ordering and key enforcement.
