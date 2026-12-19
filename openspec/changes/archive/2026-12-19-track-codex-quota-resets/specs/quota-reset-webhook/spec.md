## MODIFIED Requirements

### Requirement: Observed reset events
The service SHALL detect scheduled and unexpected native OpenAI quota resets from
fresh authoritative usage snapshots. Missing data, first samples, identity/plan/window
changes and known redemption intervals MUST NOT create reset events. Unexpected
resets MUST include same-deadline drops and exclude ordinary rolling deadline creep.
Each account/window transition SHALL produce one durable event without consolidation.
An unexpected reset attributed to a reset announcement MUST stay an unexpected event
and MUST carry a reference to that announcement with its identifier, comment, link
and announced time, which is null while the announcement names none. Every other
event MUST carry an empty announcement reference.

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

## ADDED Requirements

### Requirement: Durable reset history
Every detected reset MUST be stored with its account, window, kind, used percentage before and after, and observation time, whether or not a webhook destination is configured or its kind is selected for delivery. The observation that detects a reset MUST commit durably.

#### Scenario: No destination configured
- **WHEN** a scheduled reset is detected while webhook delivery is disabled
- **THEN** the reset is stored and no notification is enqueued

### Requirement: Redeemed reset classification
Redeeming a reset credit through codex-lb MUST be recorded whether or not webhook delivery is enabled. The first surprise drop of each window observed after the redemption MUST be classified as redeemed, including when a sample taken within 5 minutes after the redemption still showed the old usage. A later surprise drop of the same window MUST NOT be classified as redeemed.

#### Scenario: Credit shows late
- **WHEN** a sample one minute after a redemption shows the old usage and the next sample shows the drop
- **THEN** the drop is classified as redeemed

#### Scenario: Second drop after a redemption
- **WHEN** a window drops a second time after its redeemed reset was recorded
- **THEN** the second drop is classified as unexpected

