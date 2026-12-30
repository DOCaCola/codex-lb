## MODIFIED Requirements

### Requirement: Process-wide network failures are account neutral

The proxy MUST NOT record a transient, permanent, quota, rate-limit, or circuit-breaker health failure against an account when an attempt fails because the local process cannot resolve or route to the upstream host. This includes an attempt made by the native connector: when a direct connection fails in name resolution, for lack of a route, or by reaching the connect timeout, the connector MUST report that stage as a typed field, and the proxy MUST classify the attempt from that field and never from message text. Connection failures through a configured upstream proxy, refused connections and TLS failures MUST NOT be reported as a network outage. Routed proxy transport failures MUST retain a credential-safe machine-readable classification after the original exception message is sanitized. A permanent missing proxy hostname MUST remain an endpoint-scoped proxy failure rather than entering process-wide recovery.

#### Scenario: Wi-Fi transition does not poison account health

- **WHEN** an upstream attempt fails with a classified local DNS or host-route failure
- **THEN** the selected account's health counters and cooldown state are unchanged
- **AND** the selected account's circuit breaker is unchanged
- **AND** continuity ownership remains pinned to that account

#### Scenario: Routed transient DNS failure remains account neutral after sanitization

- **WHEN** an HTTP or WebSocket attempt through a resolved upstream proxy route fails with transient DNS or local route loss
- **THEN** the credential-safe routed error carries the process-network classification
- **AND** the selected account's health and circuit-breaker state are unchanged

#### Scenario: Missing proxy hostname remains endpoint scoped

- **WHEN** resolving a configured upstream proxy hostname fails with a permanent name-not-found result
- **THEN** the failure remains `upstream_unavailable`
- **AND** the proxy does not classify the host process as disconnected

#### Scenario: Native connector reports the failed network stage

- **WHEN** a direct HTTP or WebSocket connection by the native connector fails in name resolution, for lack of a route, or by reaching the connect timeout
- **THEN** the failure carries the process-network classification
- **AND** no account is penalized, excluded or replaced
- **AND** the WebSocket transport is not marked as failed
