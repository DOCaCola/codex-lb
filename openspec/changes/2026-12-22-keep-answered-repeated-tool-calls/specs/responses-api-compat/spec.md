## ADDED Requirements

### Requirement: Answered repeated tool calls stay in replayed history

In replayed request history, a flat side-effect call that repeats an earlier call but has its own call ID and its own
matching output MUST be forwarded with that output, because it is a call that ran again. An unanswered repeat, or a
repeat that reuses an earlier call ID, MUST remain filtered.

#### Scenario: Two identical flat calls were both answered

- **WHEN** replayed history contains two identical `apply_patch` calls with different call IDs, one after the other or in parallel, and each has its own output
- **THEN** both calls and both outputs are forwarded unchanged

#### Scenario: Only the repeat was answered

- **WHEN** the first of two identical flat calls has no output and the repeat has one
- **THEN** the first call is replaced by a note that it was omitted
- **AND** the repeat and its output are forwarded unchanged

#### Scenario: The repeat was not answered

- **WHEN** the second of two identical flat calls has no output
- **THEN** only the first call and its output are forwarded
