## ADDED Requirements

### Requirement: Preserve the provenance of native Claude billing metadata

The gateway SHALL preserve recognized reduced native billing metadata and SHALL only forward a client-signed native body as its original bytes after validating the selected model, account and session. The gateway MUST NOT generate a billing signature. Tool schemas, arguments, results and user text containing billing examples MUST retain their contents.

#### Scenario: Signed request requires session rebinding

- **WHEN** preparing a signed Messages request would change its session metadata
- **THEN** the gateway rejects the request before sending it upstream

#### Scenario: Signed body needs no rewrite

- **WHEN** a recognized native client supplies a signed body that passes all binding and capability checks unchanged
- **THEN** the selected Messages or counting route receives the original bytes

#### Scenario: Client supplies a reduced block

- **WHEN** the client supplies billing metadata without a signature
- **THEN** the outgoing request retains the reduced block and its absence of a signature

### Requirement: Native Claude diagnostic continuity follows completed messages

The gateway SHALL validate diagnostic predecessors against completed messages scoped to the serving identity, client, conversation and branch. It SHALL retain caller-owned prompt and tool metadata and merge required body capabilities with the caller's negotiated betas. The cache comparison SHALL disregard volatile fields in the billing line while retaining changes to instructions.

#### Scenario: Native tool continuation

- **WHEN** a native client follows a completed tool call on the same branch
- **THEN** its accepted predecessor and caller-supplied prompt ID survive forwarding

#### Scenario: Interrupted or foreign predecessor

- **WHEN** a request supplies a predecessor from an interrupted stream or another client branch
- **THEN** the gateway rejects the reference before forwarding the request

#### Scenario: Overlapping requests

- **WHEN** two requests finish in reverse send order
- **THEN** both completed IDs can be referenced explicitly within the same scope and the newer request remains the automatic predecessor
