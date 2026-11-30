## ADDED Requirements

### Requirement: Served Claude model substitution is logged
For every upstream Claude response, native or translated, the gateway SHALL compare the model named in `message_start` with the model it sent. When they differ, it SHALL log one warning naming the account, conversation, requested model and served model. A dated snapshot answering an undated or `-latest` request SHALL count as the requested model. A response that names no model SHALL NOT be reported. The comparison MUST NOT change the response, the request log or routing.

#### Scenario: Different model served
- **WHEN** a request sent as `claude-opus-5` starts with `message_start` naming `claude-sonnet-5`
- **THEN** one substitution warning names both models and the response streams unchanged

#### Scenario: Alias resolved to its snapshot
- **WHEN** a request sent as `claude-haiku-4-5` or `claude-haiku-4-5-latest` is answered by `claude-haiku-4-5-20251001`
- **THEN** no substitution is reported

#### Scenario: Different snapshot served
- **WHEN** a request sent as `claude-haiku-4-5-20251001` is answered by another dated snapshot
- **THEN** a substitution warning is logged
