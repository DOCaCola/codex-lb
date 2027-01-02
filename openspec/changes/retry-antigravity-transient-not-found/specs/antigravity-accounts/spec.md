## ADDED Requirements

### Requirement: Antigravity not-found answers
A 404 that only says the requested entity was not found, without a reason, SHALL be treated as temporary. It SHALL be retried once on the same account and then on another account, and MUST NOT cool the account down for the model. If it persists, the client SHALL receive a retryable 503. Any other not-found answer SHALL cool the account down for the model for one hour and fail over.

#### Scenario: Temporary not found
- **WHEN** an account answers "Requested entity was not found." twice and another eligible account exists
- **THEN** the request is served by the other account and the first account stays eligible for the model

#### Scenario: Temporary not found on every account
- **WHEN** every eligible account keeps giving that answer
- **THEN** the client receives a 503 instead of `model_not_found`

#### Scenario: Missing model
- **WHEN** an account answers 404 naming the model as not found
- **THEN** the account is cooled down for that model for one hour

### Requirement: Antigravity recovery ends with a spent pool
When a failure has excluded every account that could serve the request, the client SHALL receive that failure. Recovery MUST NOT continue without sending the request to another account.

#### Scenario: Only account needs verification
- **WHEN** the only eligible account answers that it requires verification
- **THEN** the client receives the verification error after one upstream request
