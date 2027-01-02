## ADDED Requirements

### Requirement: Claude server-side compaction is metered
Recorded usage of a native Claude Messages request SHALL add every `compaction` entry of `usage.iterations` to the top-level counts, for streamed and non-streamed responses. Other iteration types MUST NOT be added. Repeated cumulative usage updates MUST NOT count a pass twice. Cache writes of a pass that states no 5-minute/1-hour split SHALL leave the combined split unknown. The provider's response SHALL be forwarded unchanged.

#### Scenario: On-demand compaction
- **WHEN** a reply has zero top-level counts and one `compaction` iteration
- **THEN** the request log records the tokens of that iteration

#### Scenario: Threshold compaction
- **WHEN** a stream reports one `compaction` and one `message` iteration
- **THEN** the recorded usage is the top-level counts plus the `compaction` iteration
