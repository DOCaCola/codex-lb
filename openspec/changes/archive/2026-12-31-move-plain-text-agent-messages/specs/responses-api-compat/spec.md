## ADDED Requirements

### Requirement: Plain-text agent messages are account-neutral

Cross-account replay classification SHALL accept an `agent_message` input item whose content is entirely plain text. The replay proofs SHALL treat it as new input on the same terms as a user message. It MUST NOT stand in for prior output, a tool call or a tool result.

#### Scenario: Recognizing a plain-text agent message
- **WHEN** an agent message contains only a nonblank `author`, a nonblank `recipient`, a nonempty `content` list of nonblank `input_text` parts, and labels the replay check accepts
- **THEN** the message does not prevent cross-account replay
- **AND** for `reasoning.context=all_turns` requests those labels include an item ID made of `amsg_` and a canonical UUID

#### Scenario: Owner of a multi-agent conversation is unavailable
- **GIVEN** a complete resend whose only agent messages are plain text and which is otherwise account-neutral
- **WHEN** its owning account is unavailable and another eligible account exists
- **THEN** the existing replay policy may send the conversation, including those messages, to the other account

#### Scenario: An agent message is encrypted or malformed
- **WHEN** an agent message contains encrypted content, another part type, no content, a blank author or recipient, an unknown field, or an item ID Codex did not write
- **THEN** the request MUST NOT be replayed on another account

#### Scenario: An agent message arrives without the pending tool result
- **WHEN** a resend omits a pending tool call or its result and ends with a plain-text agent message
- **THEN** the agent message does not authorize replay

## MODIFIED Requirements

### Requirement: Durable same-owner context proof accepts agent-message follow-ups

For a prefix-verified durable HTTP bridge full resend, the service SHALL accept
well-formed `agent_message` items as fresh same-owner input after retained
completed assistant output, or after a complete direct tool-call/output suffix
that exactly settles the durable prior-response manifest. Agent messages MUST
NOT substitute for missing prior output, missing tool calls, or missing tool
outputs. Unknown or malformed agent-message shapes MUST NOT authorize replay.

The fresh bridge and bounded explicit stale-anchor recovery paths SHALL retain
the original input items and their order, including reasoning and encrypted
agent-message content, while omitting the stale `previous_response_id`.
Unless the payload is account-neutral, the request MUST remain pinned to the
proven durable account and MUST fail closed if that account is unavailable.
This proof MUST NOT make an agent message with encrypted content eligible for
account-neutral replay or relax existing operation fences,
replay limits, or the ban on replay after visible response output.

#### Scenario: Subagent message follows a settled tool loop on a replacement socket
- **GIVEN** the full input matches the durable stored prefix and settles every call in its manifest
- **AND** a new agent message follows those tool outputs
- **WHEN** the client resumes on a fresh HTTP bridge
- **THEN** the original full input is sent to the durable owner without a previous-response anchor
- **AND** encrypted content and item identifiers are preserved

#### Scenario: Same owner explicitly rejects the anchor
- **GIVEN** a prefix-verified full resend containing a valid agent follow-up
- **WHEN** upstream rejects its anchor before any response output
- **THEN** the existing fenced one-shot replacement sends the original full input without the rejected anchor to the same owner

#### Scenario: Agent message cannot cover incomplete history
- **GIVEN** a resend omits a manifest call or its output, lacks a known manifest and retained assistant output, or contains a malformed agent message
- **WHEN** the bridge verifies same-owner context
- **THEN** the agent message does not authorize unanchored replay

#### Scenario: Unavailable owner cannot move encrypted agent context
- **GIVEN** a full resend passes the same-owner proof and contains an agent message with encrypted content
- **WHEN** its durable owner is unavailable
- **THEN** no alternate account receives the request

#### Scenario: Owner-bound resend cannot fall back to raw HTTP
- **GIVEN** the bridge verifies a full resend containing an agent message with encrypted content
- **WHEN** the owner connection fails before submission or the bridge suppresses submission during cooldown
- **THEN** the proxy returns `previous_response_owner_unavailable` without retrying the request over unbound raw HTTP

#### Scenario: Owner-bound resend encounters a full bridge queue
- **GIVEN** a verified same-owner resend uses a soft prompt-cache key
- **WHEN** the bridge reports that the owner's queue is full
- **THEN** the request retains its owner and returns the queue error if it cannot proceed there

### Requirement: Native HTTP tool resends preserve owner-bound context
The HTTP Responses bridge MUST recognize a complete native tool-loop resend on its durable owner when the stored input count and fingerprint match and the response-bound pending-call manifest is exactly settled by matching direct calls and outputs. The classification MUST retain duplicate, unknown-manifest, incomplete-batch and malformed-item rejection. Native item metadata MUST be an object to qualify for this additional proof. Leading shape-valid developer controls before conversation or tool items in the verified historical prefix and completed shape-valid assistant commentary before the tool batch MUST NOT prevent this proof. Fresh developer controls and agent messages with encrypted content MUST NOT gain permission through this proof.

A qualifying fresh bridge MUST send the complete original request on its durable account without a stale injected response anchor. The bridge MUST preserve input, reasoning, compaction, metadata, instructions and prompt cache identity through the existing wire serializer. The verification view MUST NOT replace the transmitted body or authorize account-neutral replay. Implicit preferred-account fallback and owner retirement MUST NOT send an owner-bound request to another account. Conflicting file or turn-state ownership MUST retain existing fail-closed behavior.

Stale-anchor recovery using this proof MUST require the matching durable owner, unchanged payload and durable proof, an operation fence, no previously visible response output, and no prior replay. It MUST attempt at most one unanchored replay on the same account.

#### Scenario: Fresh bridge receives complete native tool history
- **GIVEN** a complete tool-loop resend matches the durable prefix and exact response-bound call manifest
- **WHEN** native metadata or completed assistant commentary precedes its matching tool results and no reusable bridge remains
- **THEN** the original complete input is sent once on the durable account without the stale anchor
- **AND** its cache key and instructions are preserved

#### Scenario: Stale anchor is rejected before visible output
- **GIVEN** the complete native tool history has an unchanged durable owner-bound proof
- **WHEN** its anchor is rejected before visible output and a valid unreplayed operation fence exists
- **THEN** recovery sends the original complete request without the anchor once on that same owner

#### Scenario: Alternate account cannot receive owner-bound context
- **GIVEN** the durable owner of a qualifying native tool resend is unavailable and another account is selectable
- **WHEN** ordinary selection or quarantined-anchor recovery runs
- **THEN** the request fails closed without sending the history to the alternate account

#### Scenario: Incomplete or malformed history does not qualify
- **WHEN** the prefix changes, the manifest is unknown, a parallel call or output is absent, an output is duplicated, commentary or metadata is malformed, or fresh developer control is inserted
- **THEN** the additional owner-bound proof is rejected

#### Scenario: Existing replay fences remain effective
- **WHEN** the operation fence is missing, a replay already occurred, output is visible, or the durable owner no longer matches
- **THEN** the native tool proof does not authorize an unanchored replay
