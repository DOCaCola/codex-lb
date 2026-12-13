## ADDED Requirements

### Requirement: Source usage is recorded from terminals of any admitted size

For a model source, request logs and API-key settlement SHALL record the usage that the
source reports in its terminal event, for every event within the per-event bound. An
event's size MUST NOT cause the usage to be dropped while the client receives the event.

#### Scenario: Large incomplete terminal keeps its tokens and cost

- **WHEN** a source ends a stream with a `response.incomplete` event larger than 1 MiB that carries usage
- **THEN** the request log records the reported input and output tokens and their cost
- **AND** the API key's reservation is finalized at that usage
