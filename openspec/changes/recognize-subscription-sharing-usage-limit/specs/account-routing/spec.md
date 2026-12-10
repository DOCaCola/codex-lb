## ADDED Requirements

### Requirement: Subscription Sharing usage limit is the account's usage limit

An upstream rejection coded `subscription_sharing_usage_limit_exceeded` SHALL
be treated as the account's spent usage limit, whatever its error type, HTTP
status or delivery form (HTTP body, stream frame, WebSocket frame). Before
output reaches the client the request SHALL move to another account. The
account SHALL be rate limited until the `resets_at` or `resets_in_seconds`
the rejection carries. When surfaced to a client it SHALL carry HTTP 429 and
keep upstream's code and message.

#### Scenario: Stream frame after acceptance
- **WHEN** an account accepts a streamed request and then sends an `error` frame with code `subscription_sharing_usage_limit_exceeded` and `resets_in_seconds` 3600
- **THEN** the request completes on another account and the first account is rate limited until about one hour later

#### Scenario: WebSocket turn
- **WHEN** a WebSocket turn is refused with that code before output
- **THEN** the turn is replayed elsewhere under the `usage_limit_reached` code

#### Scenario: No account left
- **WHEN** the rejection is surfaced to the client
- **THEN** the HTTP status is 429 and the error code is `subscription_sharing_usage_limit_exceeded`
