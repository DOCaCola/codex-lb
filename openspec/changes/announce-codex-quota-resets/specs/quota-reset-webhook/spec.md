## MODIFIED Requirements

### Requirement: Observed reset events
The service SHALL detect scheduled and unexpected native OpenAI quota resets from
fresh authoritative usage snapshots. Missing data, first samples, identity/plan/window
changes and known redemption intervals MUST NOT create reset events. Unexpected
resets MUST include same-deadline drops and exclude ordinary rolling deadline creep.
Each account/window transition SHALL produce one durable event without consolidation.
An unexpected reset attributed to an operator-entered reset announcement MUST stay
an unexpected event and MUST carry a reference to that announcement with its
identifier, announced time, comment and link. Every other event MUST carry an
empty announcement reference.

#### Scenario: Unexpected replenishment
- **WHEN** used quota falls substantially before its scheduled deadline
- **THEN** one unexpected event records before/after usage and observation time

#### Scenario: Repeated observations
- **WHEN** replicas refresh the same unchanged post-reset quota
- **THEN** they do not enqueue additional reset notifications

#### Scenario: Announced reset
- **WHEN** an unexpected reset is observed inside the tolerance of an open reset announcement
- **THEN** its event is of kind unexpected and references the announcement's identifier, announced time, comment and link
