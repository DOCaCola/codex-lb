## ADDED Requirements

### Requirement: Source usage observation shares the relay's event framing

The source usage observer MUST frame source bytes with the relay's reassembly and per-event bound. It MUST NOT truncate or skip an event in progress. A source event past the bound MUST fail the stream with `502 stream_event_too_large`.

#### Scenario: Large terminal is observed whole

- **WHEN** a source sends a `response.incomplete` or `response.completed` event larger than 1 MiB, within the per-event bound, split across many chunks
- **THEN** the observer records its terminal kind and usage

#### Scenario: Oversized source event is reported explicitly

- **WHEN** a source event exceeds the per-event bound
- **THEN** the stream fails with HTTP status 502 and error code `stream_event_too_large`
- **AND** the request is recorded as an error with that code

### Requirement: Withheld source bytes are bounded on complete frames

Bytes withheld before a source stream's first content frame MUST be bounded on complete bookkeeping frames only. That applies while a pre-content hook is armed and while a pooled account's bootstrap is read. The event in progress is bounded by the per-event limit and classified once complete.

#### Scenario: Bookkeeping-only stream fails closed

- **WHEN** a source sends only bookkeeping frames past the withheld cap
- **THEN** the stream fails with `502 invalid_upstream_response`

#### Scenario: Large first content frame is not refused

- **GIVEN** a pre-content hook is armed or a pooled account's bootstrap is being read
- **WHEN** the first content frame is larger than the withheld cap, within the per-event bound
- **THEN** the frame is classified as content once complete and delivered after the hook
