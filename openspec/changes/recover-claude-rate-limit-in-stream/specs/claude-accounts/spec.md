## MODIFIED Requirements

### Requirement: Bounded Claude transient refusal recovery
An upstream Claude refusal with status 408, 409 or any status of 500 or above, including 529, MAY be retried on the same account before generation, unless the refusal carries `x-should-retry: false`. Timeouts, local failures and invalid upstream responses MUST NOT be treated as refusals. Retries SHALL consume the shared four-send budget and fit a ten-second recovery window from dispatch entry. They SHALL share the jittered wait sequence of pre-dispatch connection recovery, starting at 250–500ms and doubling per retry; valid Retry-After SHALL be a minimum wait. Waiting SHALL be cancellable and own no admission or reservation. Repreparation SHALL enforce current authorization and history ownership. Transient refusals MUST NOT trigger credential refresh, account rotation or account/provider health penalties.

The gateway SHALL inspect SSE startup within 32 events and 64KiB. The first-frame deadline SHALL bound the wait for message_start. After it, only the stream idle bound SHALL apply, an exceeded startup bound SHALL release the held events to the client, and a broken stream SHALL be reported as a failure after stream start with its usage. Only comments/pings and message_start metadata with empty content MAY precede a recoverable overloaded_error or rate_limit_error; output usage reported by that message_start is not generation. Before any public stream event, an overloaded_error SHALL surface as 529 and a rate_limit_error SHALL surface as 429. That 429 SHALL follow the same quota cooldown and account failover as an HTTP 429. Content blocks and other generation events SHALL prohibit replay. Prelude-limit violations before message_start, connection failures after dispatch and timeouts MUST NOT acquire refusal retries. Exhaustion SHALL preserve the last refusal and its retry hint; partial generation SHALL retain normal failure/usage handling.

#### Scenario: Early SSE refusal
- **WHEN** HTTP 200 contains pings followed by overloaded_error before generation
- **THEN** the failed attempt closes and may retry on the same account without publishing its events

#### Scenario: Early SSE rate limit
- **WHEN** HTTP 200 contains message_start with empty content and positive output usage, followed by rate_limit_error
- **THEN** the refusing account receives a quota cooldown and another eligible account serves the request without the client observing the failed attempt

#### Scenario: Early SSE rate limit on every account
- **WHEN** every eligible account refuses with rate_limit_error before generation
- **THEN** the client receives a 429 with the last refusal

#### Scenario: Output already started
- **WHEN** an overload or rate limit follows a content block
- **THEN** the gateway does not replay the generation

#### Scenario: Wait exceeds recovery window
- **WHEN** Retry-After cannot fit the remaining recovery window
- **THEN** the original refusal is returned without shortening its requested wait

#### Scenario: Unexplained 503
- **WHEN** the first send returns a 503 with an HTML error page and the next send succeeds
- **THEN** the request completes on the same account without the client observing the refusal

#### Scenario: Anthropic declines a retry
- **WHEN** a 500 refusal carries `x-should-retry: false`
- **THEN** the refusal is returned without a retry

#### Scenario: Persistent outage
- **WHEN** every send returns a transient refusal
- **THEN** the last refusal is returned once the send budget or recovery window is exhausted

#### Scenario: Request defect
- **WHEN** the upstream returns 400
- **THEN** the refusal is returned without a retry

## ADDED Requirements

### Requirement: Claude refusals while quota is allowed
While a 429 refusal's headers report the unified quota status as allowed, the representative claim and the aggregate reset MUST NOT attribute the refusal to a quota window or set its deadline. They name the window closest to its limit, not an exhausted one. Retry-After, explicitly rejected windows and the 60-second default SHALL keep applying.

#### Scenario: Refusal while quota is allowed
- **WHEN** a rate limit carries an allowed unified status, a representative claim and an aggregate reset days away
- **THEN** only the requested model cools for the 60-second default
