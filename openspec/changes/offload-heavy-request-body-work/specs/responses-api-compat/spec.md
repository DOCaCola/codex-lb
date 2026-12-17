## ADDED Requirements

### Requirement: Heavy response.create bodies are prepared off the event loop

When the client frame of a WebSocket turn plus the stored history it expands to is at least 1 MiB, the proxy MUST build the upstream frame and every full-history replay body in a worker thread and MUST serialize and parse their input arrays one item at a time. The bytes produced MUST equal those of inline preparation. A turn cancelled during that work MUST release its API-key reservation.

#### Scenario: Heavy turn produces the inline frame

- **GIVEN** a response.create frame of at least 1 MiB
- **WHEN** the proxy prepares it
- **THEN** the upstream frame is built in a worker thread
- **AND** the frame and its replay body equal those of inline preparation

#### Scenario: Small delta on a heavy history

- **GIVEN** a completed turn whose history is at least 1 MiB
- **WHEN** the client sends a small delta anchored to it
- **THEN** the delta frame is built inline
- **AND** the full-history replay body is built in a worker thread

#### Scenario: Small turn stays inline

- **WHEN** the frame and its history are below 1 MiB
- **THEN** preparation runs on the event loop

#### Scenario: Cancellation during heavy preparation

- **GIVEN** a turn that holds an API-key reservation
- **WHEN** it is cancelled while its body is being prepared in a worker thread
- **THEN** the reservation is released

### Requirement: Replay-store records are processed per history item

The HTTP fallback replay store MUST encode, hash, write and decode a record one history item at a time, MUST keep the record file byte-identical to the single-pass encoding, and MUST keep a record in memory only when it fits the store's memory budget.

#### Scenario: Record bytes are unchanged

- **WHEN** a history is remembered
- **THEN** the file holds the SHA-256 of the compact JSON record, a newline and that record

#### Scenario: Large record is not kept in memory

- **WHEN** a record exceeds the store's memory budget
- **THEN** it is written to disk and not retained in memory
