## MODIFIED Requirements

### Requirement: Attribution of observed resets

The service SHALL match each unexpected long-window reset to the oldest eligible open announcement, once per account and window regardless of webhook configuration. With an estimate, match from the announcement, or from 6 hours before the estimate when that is earlier, through 24 hours after the estimate. Without an estimate, match from the announcement post through 7 days later. Saving an announcement or learning its time MUST match previously unclaimed resets in that period.

#### Scenario: Surprise reset inside the tolerance

- **WHEN** an account's weekly usage drops before its scheduled deadline two hours after the announced time
- **THEN** the reset is recorded for that account and window on the announcement

#### Scenario: Reset long before the announced deadline

- **WHEN** a reset is announced for the end of the next day and an account resets 20 hours before that time
- **THEN** the reset is attributed to the announcement

#### Scenario: Reset outside the tolerance

- **WHEN** a surprise reset was observed before the announcement and more than 6 hours before the announced time
- **THEN** nothing is attributed

#### Scenario: Announcement without a time

- **WHEN** a surprise reset is observed one hour after an announcement without a time was posted
- **THEN** the reset is attributed to that announcement

#### Scenario: Reset observed before the entry

- **WHEN** an announcement is saved whose window contains an unattributed surprise reset
- **THEN** that reset is attributed to the announcement

### Requirement: Entries from tracker reports

Reports MUST be keyed by the X post they are about, so reports of several trackers about one post share one entry. A report MUST open an entry only while its reset is pending: a post sighted within 24 hours of its publication, a scheduled reset, or one confirmed within the last 24 hours. Codex Reset reports MUST NOT open an entry for a post no other tracker reported. Grants of banked reset credits MUST NOT open or change an entry.

#### Scenario: Two trackers report one post

- **WHEN** TokenUsage sights a post and NextReset later reports the same post as scheduled with a deadline
- **THEN** one entry exists, with that deadline as its time and both trackers as sources

#### Scenario: Backfilled post

- **WHEN** a tracker lists a reset post published three days ago for the first time
- **THEN** no entry is opened

### Requirement: Entry content from tracker reports

An entry MUST take its time from the newest post for which an announcement or detail report names one, its comment from the post text without links and within the comment length, and its link from the announcing post. Its confirmation time MUST be the earliest reported confirmation. Each tracker's first sighting of each post MUST be stored with its time.

#### Scenario: Deadline arrives later

- **WHEN** an entry was opened without a time and a tracker then reports a deadline
- **THEN** the entry gets that time and unclaimed resets inside its new window are attributed

## ADDED Requirements

### Requirement: Next reset after a finished one

A Codex Reset deadline for a post that joined a finished entry MUST open the next reset's entry, or join the one an operator made for it, when the post was made after the last account reset and the deadline is later than the post. A post a tracker reported as a confirmation MUST stay with the finished entry.

#### Scenario: Next reset announced after a finished one

- **WHEN** every account has reset, TokenUsage sights a post made an hour later and Codex Reset reports a deadline the next day for it
- **THEN** the post gets its own upcoming entry with that deadline
- **AND** the finished entry keeps its time and its attributed resets

#### Scenario: Late confirmation with a deadline

- **WHEN** NextReset reported that later post as a confirmation of the finished reset
- **THEN** no entry is opened

### Requirement: Passed time of a tracked event

A NextReset time that had passed when the event's latest announcing post was published belongs to an earlier reset and MUST be ignored.

#### Scenario: Event keeps the time of the last reset

- **WHEN** NextReset adds a post to an event whose time passed an hour before that post, and Codex Reset reports a deadline the next day for the post
- **THEN** the entry of the post takes the deadline from Codex Reset
