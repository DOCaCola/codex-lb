## ADDED Requirements

### Requirement: In-stream account refusals before output fail over
When a pooled account accepts a streamed Responses request and its first frame after the bookkeeping frames is a billing
or rate-limit error, the system SHALL treat it as that account's HTTP 429 refusal: it SHALL cool the account down and
serve the request from the next account of the pool without sending the refused stream to the client.

#### Scenario: Credit exhausted before output
- **WHEN** account A streams `response.created`, `response.in_progress` and an `error` with code `credit_balance_exhausted`,
  and account B of the same pool is available
- **THEN** the client receives only account B's stream and account A is cooled down for every model until its credit renews

#### Scenario: Refusal after output
- **WHEN** the billing error arrives after a content frame
- **THEN** the error is relayed in the stream and no other account is tried

#### Scenario: Image billing refusal
- **WHEN** an image request is refused with HTTP 402 and another account of the pool is available
- **THEN** the request is served by the other account
