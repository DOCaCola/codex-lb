## ADDED Requirements

### Requirement: Responses body size warning tracks the refusing limit
When a prepared Responses request exceeds 80% of the configured Responses body limit without exceeding it, the system
SHALL log one warning for that request naming its size and the limit, however many preparation stages re-check the
request. A request below that share SHALL NOT produce the warning, even when it exceeds the upstream WebSocket message
ceiling and is sent over HTTP.

#### Scenario: Large request well below the limit
- **WHEN** a 20 MB request is prepared under a 256 MB body limit
- **THEN** no size warning is logged

#### Scenario: Request near the limit
- **WHEN** a 210 MB request is prepared under a 256 MB body limit and three preparation stages check it
- **THEN** exactly one warning is logged, naming the request size and the 256 MB limit
