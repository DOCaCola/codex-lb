## ADDED Requirements

### Requirement: Model source requests wait out a local network outage

When a Responses or native Claude Messages request for a hosted model source fails before dispatch because the local process cannot resolve, route to, or connect in time to the provider, the proxy MUST repeat it on the same source with bounded backoff until it connects or the outage has lasted 10 minutes for that request.

#### Scenario: Provider becomes reachable again

- **WHEN** DNS resolution for a hosted provider fails and recovers within 10 minutes
- **THEN** the waiting request is sent once on the same source
- **AND** the client receives the normal response

### Requirement: Outlasted model source outages are reported once

When the wait ends without a connection, the proxy MUST report `model_source_unreachable` with a retry time of 30 seconds. It MUST NOT wait or retry again for the same outage and MUST NOT put the source on cooldown.

#### Scenario: Outage outlasts the wait

- **WHEN** a hosted provider stays unreachable for 10 minutes because the local network is down
- **THEN** the client receives `model_source_unreachable` with `Retry-After: 30`
- **AND** provider-specific connect retries do not run afterwards

### Requirement: Only outages of the local network hold a request

Refused connections, TLS failures, failures of a configured upstream proxy and failures after dispatch MUST NOT start the outage wait. Operator-run `openai_compatible` servers, requests whose client is not watched for disconnects, and account warm-ups MUST fail immediately.

#### Scenario: Operator server is down

- **WHEN** the host name of an `openai_compatible` server does not resolve
- **THEN** the request fails immediately, because that server can be down while this host is online

#### Scenario: Unwatched request fails immediately

- **WHEN** a direct chat completion, embedding, image or warm-up request cannot reach its provider
- **THEN** it fails without waiting, so that no paid request is sent for a client that has left
