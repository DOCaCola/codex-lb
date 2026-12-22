## ADDED Requirements

### Requirement: Rejected requests are reported as client errors

When a failure before any output is answered with an HTTP error and its code rejects the request itself, such as
`context_length_exceeded` or `invalid_prompt`, the status SHALL be 400 even when the error carries no type or HTTP
status. This applies to Responses, Chat Completions, Messages and compaction. Authentication, quota and availability
codes SHALL keep their own statuses, and a masked `previous_response_not_found` SHALL stay HTTP 502.

#### Scenario: Rejection without an error type

- **WHEN** the upstream answers a non-streaming request with `response.failed`, code `invalid_prompt` and no error type
- **THEN** the client receives HTTP 400 with that error code

#### Scenario: Upstream failure without an error type

- **WHEN** the upstream answers a non-streaming request with `response.failed`, code `server_error` and no error type
- **THEN** the client receives HTTP 502
