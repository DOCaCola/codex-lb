# account-turbo-mode Specification

## Purpose
Define how each Codex account selects and updates service tiers while preserving conversation continuity.

## Requirements

### Requirement: Turbo mode selects the fastest tier per account

While turbo mode is enabled on a Codex account, the service SHALL send each
request routed to that account with the Ultrafast service tier when Ultrafast
use is enabled and the account's catalog offers it for the requested model,
otherwise with the priority tier when offered, otherwise with the client's
requested tier. Request logs MUST record the tier actually sent.

#### Scenario: Ultrafast available
- **GIVEN** turbo with Ultrafast enabled on an account whose catalog offers Ultrafast for the model
- **WHEN** a request is routed to that account
- **THEN** it is sent with the Ultrafast tier

#### Scenario: Only Fast available
- **GIVEN** turbo on an account whose catalog offers only priority for the model
- **WHEN** a request is routed to that account
- **THEN** it is sent with the priority tier

### Requirement: Turbo mode yields to enforced tiers and failover

An API key's enforced service tier SHALL take precedence over turbo mode.
When a request fails over to another account, the client's original tier
MUST be restored.

#### Scenario: Enforced API key tier
- **GIVEN** an API key with an enforced service tier
- **WHEN** its request is routed to a turbo account
- **THEN** it is sent with the enforced tier

#### Scenario: Failover to a non-turbo account
- **GIVEN** a request first stamped for a turbo account
- **WHEN** it fails over to an account without turbo
- **THEN** it is sent with the client's original tier

### Requirement: Turbo mode ends at the next weekly reset

When auto-off is set, the service SHALL end turbo mode on an account as soon
as any reset of its weekly window is detected, whether scheduled, unexpected
or redeemed. Reset detection MUST operate regardless of whether the quota
webhook is enabled. Resets of shorter windows MUST NOT end turbo mode.

#### Scenario: Redeemed reset with auto-off
- **GIVEN** turbo with auto-off enabled
- **WHEN** a usage snapshot shows the weekly window was reset by a redeemed credit
- **THEN** turbo mode is ended for that account

#### Scenario: Auto-off disabled
- **GIVEN** turbo with auto-off disabled
- **WHEN** a weekly reset is detected
- **THEN** turbo mode stays enabled

### Requirement: Turbo mode respects fast-mode prohibition

The service SHALL reject enabling turbo mode while fast mode is prohibited,
and SHALL end turbo mode on every account when fast mode becomes prohibited.

#### Scenario: Enable while prohibited
- **GIVEN** fast mode is prohibited
- **WHEN** an operator enables turbo on an account
- **THEN** the request is rejected with `fast_mode_prohibited`

#### Scenario: Prohibit while turbo is active
- **GIVEN** turbo is enabled on one or more accounts
- **WHEN** fast mode is prohibited
- **THEN** turbo mode is ended on all accounts

### Requirement: Turbo changes apply on reused connections

Codex requests MUST resolve the selected account's committed Turbo policy on each new turn, including direct WebSockets and the HTTP Responses bridge. Changes MUST preserve account affinity, the open socket, prompt cache identity and valid response anchors. An in-flight response MUST keep its original accounting. The proxy MUST propagate changes through the routing cache and keep API-key tier enforcement authoritative.

#### Scenario: Enable and cancel during a conversation
- **WHEN** Turbo is enabled, changed or cancelled between requests on an open connection
- **THEN** the next request uses the current permitted tier for either Persistent or a fixed effort
- **AND** the proxy keeps the original connection and records the tier sent

#### Scenario: Automatic cancellation on a reused connection
- **WHEN** a weekly reset with auto-off or a global Fast prohibition ends Turbo
- **THEN** subsequent requests on the connection no longer carry a Turbo override

#### Scenario: Concurrent refresh
- **WHEN** a routing cache refresh reads older state while an operator changes Turbo
- **THEN** the refresh cannot undo the newer local change
- **AND** subsequent committed changes from another replica are applied on refresh

### Requirement: Turbo mode ends when the weekly quota is used up

The service SHALL end turbo mode on an account when a polled or live usage
reading shows that a weekly or longer window was fully used after turbo was
enabled, regardless of the auto-off setting. A fully used shorter window MUST
NOT end turbo mode.

While the current weekly window is fully used, the service SHALL accept
enabling turbo mode only if the account has credits its credit policy allows it
to spend.

#### Scenario: Weekly quota used up with auto-off disabled
- **GIVEN** turbo with auto-off disabled, enabled while weekly quota was left
- **WHEN** a usage reading shows the weekly window at 100% used
- **THEN** turbo mode is ended for that account
- **AND** later requests, including those served from credits, carry no turbo tier

#### Scenario: Enable on credits
- **GIVEN** the account's current weekly window is at 100% used and it has credits it may spend
- **WHEN** an operator enables turbo
- **THEN** turbo is enabled and requests served from credits carry the turbo tier
- **AND** further readings of that window at 100% used do not end it

#### Scenario: Later weekly window used up
- **GIVEN** turbo was enabled on credits with auto-off disabled and the weekly quota has since reset
- **WHEN** a usage reading shows the new weekly window at 100% used
- **THEN** turbo mode is ended for that account

#### Scenario: Enable while the weekly quota is used up
- **GIVEN** the account's current weekly window is at 100% used
- **AND** its credit balance is empty or its credit policy forbids spending credits
- **WHEN** an operator enables turbo
- **THEN** the request is rejected with `weekly_quota_drained`

#### Scenario: Change options of running turbo without credits left
- **GIVEN** turbo is on, the weekly window is at 100% used and the credits have run out
- **WHEN** an operator changes a turbo option
- **THEN** the change is accepted

#### Scenario: Only the 5h window is used up
- **GIVEN** turbo is enabled and the weekly quota has capacity left
- **WHEN** a usage reading shows the 5h window at 100% used
- **THEN** turbo mode stays enabled
