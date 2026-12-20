## ADDED Requirements

### Requirement: Track long quota windows only

Codex reset detection MUST use reported duration. Only windows of at least one week qualify for reset baselines, events and webhook deliveries. Live usage and availability MUST continue to reflect every limit.

#### Scenario: Weekly limit in the primary slot
- **WHEN** a single 10080-minute primary window resets
- **THEN** it produces a weekly reset even without a secondary slot

#### Scenario: Short window refills
- **WHEN** a 300-minute limit refills on schedule, early or alongside a weekly reset
- **THEN** that limit creates no reset history or webhook delivery

## MODIFIED Requirements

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

### Requirement: Redeemed reset classification
Redeeming a reset credit through codex-lb MUST be recorded whether or not webhook delivery is enabled. The first surprise drop of each tracked window observed after the redemption MUST be classified as redeemed, including when a sample taken within 5 minutes after the redemption still showed the old usage. A later surprise drop of the same window MUST NOT be classified as redeemed.

#### Scenario: Credit shows late
- **WHEN** a sample one minute after a redemption shows the old usage and the next sample shows the drop
- **THEN** the drop is classified as redeemed

#### Scenario: Second drop after a redemption
- **WHEN** a window drops a second time after its redeemed reset was recorded
- **THEN** the second drop is classified as unexpected
