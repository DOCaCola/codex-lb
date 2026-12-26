## ADDED Requirements

### Requirement: Next reset inside a tracked event

When a tracker adds a new announcement to the event of an earlier reset, the service MUST treat it as the next reset if the post was published after the first reset attributed to that entry. The next reset MUST get its own entry, or join the entry an operator made for it, and later posts of the event MUST belong to it. A post that only updates the time, or that was published before any attributed reset, MUST update the existing entry. An earlier post MUST keep the time and text it was reported with once a later post gives the event's time.

#### Scenario: Second announcement during the rollout

- **WHEN** one account has reset for an announcement and a tracker adds a later announcement with a new deadline to the same event
- **THEN** the later announcement gets its own upcoming entry with that deadline
- **AND** the first entry keeps its time and its attributed resets

#### Scenario: Reset postponed before the rollout

- **WHEN** no account has reset and a tracker adds a later announcement with a new deadline to the same event
- **THEN** the existing entry gets the new deadline and no entry is opened

#### Scenario: Entry made by hand

- **WHEN** an operator already entered the next reset
- **THEN** the announcement joins the operator's entry and keeps its values
