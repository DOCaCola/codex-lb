## ADDED Requirements

### Requirement: Antigravity stated quota resets
A 429 rejection SHALL be read from its message and its `google.rpc.LocalizedMessage` details together. A reset stated there as "Resets in <duration>" SHALL explain the rejection, SHALL serve as its retry delay when RetryInfo is absent, outranking a shorter `Retry-After`, and SHALL set the reset of a quota rejection that carries no structured reset.

#### Scenario: Reset stated behind a generic message
- **WHEN** a 429 says "Resource exhausted" and its LocalizedMessage says "Individual quota reached. Resets in 1h19m6s."
- **THEN** it is classified as quota exhaustion resetting in 1 hour 19 minutes 6 seconds, also when `Retry-After: 8` is present

#### Scenario: Structured reset wins
- **WHEN** the same rejection also carries ErrorInfo `quotaResetTimeStamp`
- **THEN** the quota resets at that timestamp

#### Scenario: Stated reset is not a bare rejection
- **WHEN** a 429 without details says "Resource has been exhausted. Resets in 2h."
- **THEN** it is quota exhaustion resetting in 2 hours, not an unexplained 429
