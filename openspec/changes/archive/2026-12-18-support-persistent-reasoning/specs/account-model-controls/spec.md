## ADDED Requirements

### Requirement: Persistent reasoning eligibility

Account reasoning restrictions SHALL accept `persistent` for models whose catalog lists
it. A request whose wire effort is `disabled` for such a model SHALL be evaluated as
`persistent`; on any other model `disabled` is evaluated unchanged. The request itself
MUST NOT be rewritten.

#### Scenario: Persistent-only account
- **GIVEN** an account restricts `gpt-6.3-astra` to `persistent`
- **WHEN** a request for `gpt-6.3-astra` arrives with wire effort `disabled`
- **THEN** the account is eligible and upstream receives `disabled`

#### Scenario: Persistent excluded
- **GIVEN** an account restricts `gpt-6.3-astra` to `low` and `high`
- **WHEN** a request for `gpt-6.3-astra` arrives with wire effort `disabled`
- **THEN** that account is ineligible
