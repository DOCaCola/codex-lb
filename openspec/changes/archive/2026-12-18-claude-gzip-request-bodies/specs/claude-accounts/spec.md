## ADDED Requirements

### Requirement: Claude request body encoding
Messages and count_tokens bodies SHALL be sent as compact JSON and, from 4096 characters, gzip-encoded, like Claude Code. A native signed body SHALL keep its bytes. A gzip body rejected with 400, 403 or 415 by a non-Anthropic responder, or as invalid JSON by Anthropic, SHALL be re-sent uncompressed once, after which compression stays off for the process.

#### Scenario: Large body
- **WHEN** a Messages body serializes to 4096 characters or more
- **THEN** it is sent with `Content-Encoding: gzip` and decompresses to the compact JSON

#### Scenario: Small body
- **WHEN** a body serializes to fewer than 4096 characters
- **THEN** it is sent uncompressed

#### Scenario: Signed native body
- **WHEN** a native Claude Code body carries a billing signature
- **THEN** the compressed body decompresses to the client's original bytes

#### Scenario: Encoding rejected
- **WHEN** a gzip body is answered with 415 without a `req_` request ID or `cf-ray`
- **THEN** the same body is re-sent uncompressed and later bodies are not compressed

#### Scenario: Ordinary client error
- **WHEN** Anthropic answers a gzip body with a 400 that is not an invalid-JSON error
- **THEN** the error is returned without a resend
