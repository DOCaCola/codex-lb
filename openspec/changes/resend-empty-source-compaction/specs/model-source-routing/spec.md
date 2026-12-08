## ADDED Requirements

### Requirement: Rejected source compaction summaries settle as errors

The proxy SHALL check a source summarization turn before the dispatch settles
it. A summary the proxy rejects SHALL reach the client as an `error` event and
SHALL be recorded as an `error` with the relayed error code, keeping the usage
the source reported.

#### Scenario: Summary without text is recorded as an error
- **WHEN** a source summarization turn completes without summary text
- **THEN** the client receives an `error` event with code `model_source_compaction_empty`
- **AND** the request log records the attempt as `error` with that code and the source's usage

### Requirement: Completed source answers relayed as failures follow the wire

When a source completes an answer that the client receives as a failure, the
request log SHALL record that failure's code and message.

#### Scenario: Completed answer relayed as a failure
- **WHEN** a source completes with reported usage but the client receives a failure terminal
- **THEN** the request log records the relayed failure's code and message

### Requirement: Empty source compaction summaries are resent once

A source summarization turn that completes without summary text SHALL be sent
again once to the same source before the client receives anything but
keepalives. Each attempt SHALL be its own dispatch with its own request-log
row. A second empty summary SHALL reach the client as
`model_source_compaction_empty`. Other invalid summaries SHALL produce
`model_source_compaction_invalid` without a resend.

#### Scenario: Resend produces the summary
- **WHEN** the first summarization turn completes without summary text and the resend returns a summary
- **THEN** the client receives only the compaction checkpoint
- **AND** the request log has an `error` row for the first attempt and a `success` row for the resend

#### Scenario: Resend is empty too
- **WHEN** both summarization turns complete without summary text
- **THEN** the client receives `model_source_compaction_empty` and no checkpoint

#### Scenario: Invalid summary is not resent
- **WHEN** a summarization turn returns a tool call instead of a summary
- **THEN** the source is called once and the client receives `model_source_compaction_invalid`

