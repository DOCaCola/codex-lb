# Quota reset webhook

## Purpose

Notify operators of observed native OpenAI account quota replenishment through an
optional secure HTTP webhook.

## Requirements

### Requirement: Observed reset events
The service SHALL detect scheduled and unexpected long-window resets from fresh OpenAI quota samples. Missing data, first samples and identity, plan or duration changes MUST NOT create events. Unexpected drops include same-deadline drops and exclude rolling deadline drift. Each account/window transition creates one event. An announced surprise stays unexpected and carries the announcement ID, comment, link and optional time. Other events carry a null reference.

#### Scenario: Unexpected replenishment
- **WHEN** used quota falls substantially before its scheduled deadline
- **THEN** one unexpected event records before/after usage and observation time

#### Scenario: Repeated observations
- **WHEN** replicas refresh the same unchanged post-reset quota
- **THEN** they do not enqueue additional reset notifications

#### Scenario: Announced reset
- **WHEN** an unexpected reset is observed inside the matching window of an open reset announcement
- **THEN** its event is of kind unexpected and references the announcement's identifier, announced time, comment and link

#### Scenario: Announcement without a time
- **WHEN** an unexpected reset is attributed to an announcement that names no time
- **THEN** the announcement reference carries a null announced time

### Requirement: Isolated webhook delivery
Delivery SHALL run outside inference and snapshot transactions with expiring claims,
bounded retries and stable event IDs. Receivers MUST be told delivery can repeat.
Disabled or changed destinations MUST cancel pending old-generation events.

#### Scenario: Temporary receiver failure
- **WHEN** delivery returns a retryable error
- **THEN** retry preserves the event ID and body within a finite attempt/time budget

### Requirement: Secure operator configuration
Settings SHALL offer one optional HTTP or HTTPS destination, event-kind filters, optional
HMAC signing, test delivery and status. Secrets MUST be encrypted and masked.
Private and loopback destinations SHALL be allowed without DNS address filtering.
Redirects MUST NOT be followed. Only
authorized dashboard administrators SHALL configure or test delivery.

#### Scenario: Private DNS resolution
- **WHEN** a configured hostname resolves to a private address during delivery
- **THEN** delivery uses normal DNS resolution and may connect to that address

### Requirement: Destination draft visibility
The URL editor SHALL load the saved URL for authorized operators, mask input by
default and offer an accessible show/hide control. Saving SHALL restore masking.
Clearing the URL and saving SHALL remove the destination and disable delivery.
There SHALL NOT be separate URL change or deletion actions.

#### Scenario: Inspect a destination before saving
- **WHEN** an operator toggles draft visibility
- **THEN** the entered URL is revealed or masked without changing its value or saving

### Requirement: Explicit saved destination disclosure
Authorized operators SHALL load the saved URL through a permission-checked,
non-cacheable read. Ordinary settings responses MUST remain masked and the signing
secret MUST NOT be disclosed. Leaving the editor SHALL discard the local value.
Failure to load the URL MUST block saves to prevent accidental deletion.
The signing secret removal control SHALL be a button shown only when a secret
exists, and removal SHALL take effect upon Save.

#### Scenario: Reveal saved destination
- **WHEN** an authorized administrator requests the saved destination
- **THEN** only the URL is returned with Cache-Control no-store and the action is audited without its value

#### Scenario: Unauthorized disclosure
- **WHEN** a dashboard user without ops-write permission requests the saved destination
- **THEN** access is denied

### Requirement: Operational authorization
Webhook configuration, testing and destination disclosure SHALL require ops-write
permission, not security-write or security step-up. Authentication and authorization
failures SHALL be distinguished from invalid webhook settings in the dashboard.

#### Scenario: Operator without a step-up factor
- **WHEN** an authenticated operator with ops-write permission saves valid webhook settings
- **THEN** the save succeeds without requiring a local password or two-factor setup

### Requirement: Durable reset history
Every detected reset MUST be stored with its account, window, kind, used percentage before and after, and observation time, whether or not a webhook destination is configured or its kind is selected for delivery. The observation that detects a reset MUST commit durably.

#### Scenario: No destination configured
- **WHEN** a scheduled reset is detected while webhook delivery is disabled
- **THEN** the reset is stored and no notification is enqueued

### Requirement: Redeemed reset classification
Redeeming a reset credit through codex-lb MUST be recorded whether or not webhook delivery is enabled. The first surprise drop of each tracked window observed after the redemption MUST be classified as redeemed, including when a sample taken within 5 minutes after the redemption still showed the old usage. A later surprise drop of the same window MUST NOT be classified as redeemed.

#### Scenario: Credit shows late
- **WHEN** a sample one minute after a redemption shows the old usage and the next sample shows the drop
- **THEN** the drop is classified as redeemed

#### Scenario: Second drop after a redemption
- **WHEN** a window drops a second time after its redeemed reset was recorded
- **THEN** the second drop is classified as unexpected

### Requirement: Track long quota windows only

Codex reset detection MUST use reported duration. Only windows of at least one week qualify for reset baselines, events and webhook deliveries. Live usage and availability MUST continue to reflect every limit.

#### Scenario: Weekly limit in the primary slot
- **WHEN** a single 10080-minute primary window resets
- **THEN** it produces a weekly reset even without a secondary slot

#### Scenario: Short window refills
- **WHEN** a 300-minute limit refills on schedule, early or alongside a weekly reset
- **THEN** that limit creates no reset history or webhook delivery

### Requirement: One reset per quota cycle

When a reset moves a window's deadline, samples that still report the ended deadline, with a tolerance of 60 seconds, MUST NOT change the reset baseline and MUST NOT create an event. A reset that keeps the deadline ends no cycle, so a later drop with the same deadline MUST still be detected.

#### Scenario: Old usage reported again during a rollout

- **WHEN** a window reset from 98% to 0% with a new deadline, then reports 98% with the old deadline and then 0% with the new one
- **THEN** one reset is recorded and one notification is enqueued

#### Scenario: Next reset of the new cycle

- **WHEN** the window later drops from 40% to 0% in the new cycle
- **THEN** a second reset is recorded
