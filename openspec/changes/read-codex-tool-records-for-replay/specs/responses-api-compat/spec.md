## MODIFIED Requirements

### Requirement: Self-contained Codex context replay envelopes
The account-neutral fresh-replay validator SHALL recognize `reasoning.context=all_turns` requests containing fully supplied messages and additional-tools bundles with Codex-local UUID labels.

#### Scenario: Classifying local replay labels
- **WHEN** the replay validator encounters labels on history items
- **THEN** It SHALL accept canonical UUID labels with `msg_`, `at_`, `fc_`, `fco_`, `ctc_`, `ctco_`, `tsc_` and `tso_` prefixes on the corresponding message, additional-tools, function, custom-tool and tool-search items.
- **AND** It SHALL also recognize exactly 50 lowercase hexadecimal characters after `msg_` on assistant messages and after `fc_`, `ctc_` or `tsc_` on tool calls.
- **AND** An item carrying a label that Codex did not write SHALL be judged with all its labels by the ordinary replay checks.
- **AND** Classification MAY omit these labels and validated transcript metadata from a temporary projection, but MUST NOT rewrite the dispatched body.

#### Scenario: Validating replay metadata
- **WHEN** the client supplies transcript or client metadata
- **THEN** Transcript metadata SHALL contain only an optional nonblank `turn_id`, an optional finite nonnegative numeric `create_time`, an optional nonempty list of nonblank `content_item_kinds`, an optional nonempty `content_item_metadata` list, an optional nonblank `cell_id`, an optional boolean `tool_calls_complete`, and an optional `executed_tool_calls` list, which MAY be empty.
- **AND** Each `content_item_metadata` entry SHALL contain only a nonempty `provenance` object whose values are nonblank strings or booleans without account-scoped state.
- **AND** Each `executed_tool_calls` entry SHALL contain only a nonblank `name` and the call's `arguments`; an entry that also carries result data MUST continue to prevent cross-account replay.
- **AND** The newly accepted client metadata keys SHALL be limited to nonblank string values for `session_id`, `thread_id`, `turn_id`, `parent_turn_id`, and `root_turn_id`, in addition to existing permitted keys.

#### Scenario: Reading a Codex history

- **WHEN** a context request contains a `configuration_update` item with only account-neutral `reasoning` settings, or assistant text with empty `annotations` or `logprobs`
- **THEN** classification SHALL ignore that item or those labels, and the dispatched body SHALL keep them
- **AND** developer messages SHALL NOT prevent proof of prior output while no tool call is waiting for its result
- **AND** non-empty annotations or log probabilities, unknown configuration fields, and developer messages inside an open tool batch MUST continue to prevent cross-account replay

#### Scenario: A tool returned an empty text part

- **WHEN** a tool output list contains a text part whose text is empty
- **THEN** that part SHALL NOT prevent cross-account replay
- **AND** an empty text part in a message MUST continue to prevent it

#### Scenario: Checking a namespace declaration
- **WHEN** the client declares a tool namespace
- **THEN** Client tool namespaces SHALL contain only a nonblank name, an optional textual description, and a nonempty list of independently validated function or custom tool declarations.
- **AND** Unknown namespace fields, nested namespaces, and hosted-resource tools within a namespace MUST remain nonportable.

#### Scenario: Applying the existing replay restrictions
- **WHEN** the proxy considers the request for replay
- **THEN** Unknown encrypted retained state, stored response/conversation references, input file IDs, container/vector-store references, incomplete tool exchanges, malformed local labels, and unknown metadata fields MUST continue to prevent cross-account replay.
- **AND** A non-null input item `type` that is not a string MUST make the request ineligible for cross-account replay without raising a classification exception.
- **AND** This requirement MUST NOT relax strict ownership or bypass API-key account scope, failure settlement or retry exclusions.

#### Scenario: Projecting an authenticated context output
- **WHEN** classification processes an authenticated context tool output
- **THEN** Authenticated context tool outputs MAY replace only verified native ciphertext parts in the classification projection.
- **AND** HTTP streaming and WebSocket request state SHALL carry this verification evidence internally and MUST NOT accept it from client fields.
- **AND** The upstream request MUST preserve the native ciphertext.
- **AND** A complete tool exchange with recognized namespace and transcript metadata SHALL remain eligible for the existing replay policy; unverified ciphertext and encrypted reasoning MUST remain fenced.

#### Scenario: Pre-visible quota rejection can change accounts
- **GIVEN** a fully supplied Codex context request containing only the recognized envelope and client-side tool declarations
- **WHEN** account A returns HTTP 429 before any output becomes visible
- **THEN** the existing retry policy may exclude A and submit the unchanged body to eligible account B

#### Scenario: An envelope also contains retained account state
- **GIVEN** a recognized Codex context envelope containing unverified encrypted retained input or a stored account-specific reference
- **WHEN** account A is rejected or becomes unavailable
- **THEN** the proxy does not submit that retained body to account B

#### Scenario: Verified context results survive pre-visible quota rotation
- **GIVEN** a complete tool exchange containing authenticated context output and no other account-specific state
- **WHEN** an HTTP or WebSocket request receives a pre-visible quota rejection
- **THEN** existing retry policy may send the same native ciphertext to another eligible account
- **AND** the request retains ordinary reservation settlement, file ownership and retry exclusions

#### Scenario: An input item has a non-string type
- **GIVEN** an `all_turns` request contains an input item with an array or object as its `type`
- **WHEN** the proxy classifies replay eligibility
- **THEN** it denies cross-account replay without changing the request body
- **AND** an ordinary upstream validation rejection reaches the HTTP client without a proxy classification error
