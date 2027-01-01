## ADDED Requirements

### Requirement: Time update filed as its own event

When a NextReset event holds a time update and no announcement, the service MUST apply the update to the reset announced by the post the event's announcement group names, which MAY be any post linked to an entry. An update whose event names no announcing post MUST be ignored. The group of an event that holds an announcement MUST NOT replace that announcement.

#### Scenario: Time given in a later post

- **WHEN** an entry follows a post and a second post of the same announcement, and NextReset reports a new time as its own event whose group names the second post
- **THEN** the entry gets the new time
- **AND** no other entry is opened

#### Scenario: Operator saved the entry

- **WHEN** an operator saved the entry before the update arrives
- **THEN** the entry keeps the operator's time and lists the update as a source

### Requirement: Time update before its announcement

When no entry has the post a separate time update names and the event's reset is pending, the update MUST open an entry for the named post, dated with that post's publication time.

#### Scenario: Update seen before the announcement

- **WHEN** the named post is unknown and the update's reset is scheduled
- **THEN** an entry with the new time is opened, and later reports about the named post join it
