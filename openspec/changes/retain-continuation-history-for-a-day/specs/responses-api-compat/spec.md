## MODIFIED Requirements

### Requirement: Bounded private continuation storage
Replay state MUST expire 24 hours after its turn ended, without read-based renewal, survive ordinary process restarts, and be limited to 1000 entries, 64 MiB of resident serialized entries, 256 MiB per entry, and 1 GiB aggregate retained files. When a turn that continued from a retained response completes and is itself retained, the response it continued from is superseded: it MUST stay available for one further hour, so a retry of that turn can continue from it, and it MUST be evicted before any entry that is not superseded when a budget is exceeded. A turn retained as incomplete or interrupted MUST NOT supersede the response it continued from, because a client may discard it and continue from that response. Native HTTP fallback and stateless model sources share one store and MUST apply the same retention to it. Publication MUST be atomic, integrity checked on load, and file permissions private. Expired entries MUST never replay and MUST be reclaimed on cache access and periodic per-replica maintenance. Cache read/write failures MUST preserve client recovery and completion settlement. Cross-key and cross-conversation requests MUST NOT read retained content.

#### Scenario: Restart and eviction
- **WHEN** the process restarts with valid cache files
- **THEN** unexpired scoped entries remain available and expired or evicted entries require client replay

#### Scenario: A conversation resumes after a pause of hours
- **GIVEN** a model-source response retained four hours ago that no later turn continued from
- **WHEN** the client sends a turn naming it as ``previous_response_id``
- **THEN** the proxy expands the turn with the retained history and dispatches it

#### Scenario: A continued response keeps an hour
- **GIVEN** a retained response A and a turn B that continued from A
- **WHEN** B completes and is retained
- **THEN** A stays available for one hour and B for 24 hours

#### Scenario: An incomplete turn supersedes nothing
- **GIVEN** a retained response A and a turn B that continued from A
- **WHEN** B ends incomplete and is retained
- **THEN** A and B both stay available for 24 hours

#### Scenario: A busy conversation does not evict a paused one
- **GIVEN** the last response of a paused conversation and a second conversation whose turns each continue from the previous one
- **WHEN** the second conversation's records exceed the entry or byte budget
- **THEN** its superseded records are evicted and the paused conversation's last response stays available
