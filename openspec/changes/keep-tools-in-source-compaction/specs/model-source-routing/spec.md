## MODIFIED Requirements

### Requirement: Source compaction history safety
Source compaction MUST reject unresolved previous-response or conversation handles
with an actionable client error requesting materialized history. Source requests
MUST reject unreadable native compaction checkpoints rather than replace history
with a placeholder. Valid proxy-owned summaries MUST remain portable. Both the
dedicated compact endpoint and terminal compaction triggers SHALL use the selected
source for summarization. Source history MUST be materialized before dispatch
without native compact size reduction. Portable text, tool results and images
MUST NOT be omitted or shortened to meet the native compact wire budget. Source
summarization SHALL disable automatic input truncation. Unsupported state,
provider capacity refusals and incomplete output MUST return errors without a
successful compaction checkpoint or replacement of retained original history.
Native OpenAI compact wire behavior SHALL remain unchanged.
Source model request overrides MUST NOT replace compaction history/instructions,
enable tools or automatic truncation, or attach persisted continuation handles.
Summarization SHALL carry the client's tools, parallel_tool_calls and
prompt_cache_key unchanged so its prompt prefix matches ordinary turns. Claude and
Antigravity summarization SHALL also carry the client's tool_choice unchanged;
other sources SHALL receive a tool_choice of none when the conversation declares
tools and no tool_choice otherwise. The summarization instruction
SHALL forbid tool calls, and tool, custom-tool or hosted-search output MUST fail
compaction without a checkpoint or replacement of retained original history.
Claude compaction MUST authenticate signed history and SHALL prefer the account
that produced its latest signed block. Completed signed thinking produced on
another account or model, or whose historical signature the upstream rejects,
SHALL reach the summarizer as readable historical assistant text in original
order without fabricated signatures; completed redacted thinking, which has no
readable content, SHALL produce no wire block. All other signed thinking,
including the active turn of the client-supplied history, SHALL be forwarded
verbatim on any Claude route. Active hosted search state MUST remain bound to
its original account and model or fail explicitly.

#### Scenario: Unresolved compact continuation
- **WHEN** source compaction includes a previous-response handle whose history cannot be resolved
- **THEN** the proxy returns a client error without dispatching a summary request

#### Scenario: Retained compact continuation
- **WHEN** source compaction includes a resolvable previous-response handle
- **THEN** the proxy materializes the history before dispatching a stateless summarization request

#### Scenario: History exceeds the native compact budget
- **WHEN** source compaction contains readable history above 100k estimated tokens
- **THEN** the summarizer receives the complete history in original order with images and tool-result contents preserved

#### Scenario: Source capacity refusal
- **WHEN** the source rejects a compact request because complete history exceeds its capacity
- **THEN** the error is returned without retrying shortened history, emitting a successful checkpoint or replacing retained original history

#### Scenario: Native compaction compatibility
- **WHEN** native OpenAI compact serialization is used
- **THEN** its existing normalization and wire-budget behavior remain active

#### Scenario: Claude compaction reuses the conversation prefix
- **WHEN** Claude compacts a conversation whose requests declare tools, over the compact endpoint or a terminal compaction trigger
- **THEN** the summarizer receives the same tools, tool choice and system as an ordinary turn, with the turn's messages as an unchanged prefix followed by the summarization instruction

#### Scenario: Summarizer calls a tool
- **WHEN** the source returns a tool, custom-tool or hosted-search call during compaction
- **THEN** the proxy returns model_source_compaction_invalid without a checkpoint and retained original history remains usable

#### Scenario: Tool-free source summarization
- **WHEN** OpenRouter or another OpenAI-compatible source compacts a conversation that declares tools
- **THEN** the summarization request carries the same tools and prompt cache key as an ordinary turn and a tool_choice of none

#### Scenario: Signed Claude history on another route
- **WHEN** compaction runs on another account or model than completed signed thinking, its owner is unavailable, completed owners differ or the upstream rejects a historical signature
- **THEN** the summarizer receives that thinking as readable assistant text with all other history unchanged, without signatures from another route

#### Scenario: Active signed thinking on another route
- **WHEN** compaction runs on another account or model than signed thinking in the active turn of the client-supplied history
- **THEN** the summarizer receives that thinking verbatim with its signature

#### Scenario: Signed Claude history cannot be preserved
- **WHEN** compaction contains active hosted search state whose owner or model is unavailable or conflicting
- **THEN** it returns an error without dispatching or dropping that state

#### Scenario: Conflicting model overrides
- **WHEN** source request overrides replace input or enable tools, persisted continuation or automatic truncation
- **THEN** the protected compaction contract remains active while compatible generation overrides can still apply

### Requirement: Source-owned terminal compaction uses the selected model source

Terminal compaction requests SHALL participate in Responses model-source
selection on the HTTP route. A selected source SHALL receive an ordinary,
streaming summarization request rather than the private
`compaction_trigger` protocol. The request MUST omit structured-output
controls and the terminal trigger, carry tool declarations as the Source
compaction history safety requirement defines, reject unresolved continuation
identifiers and append the Codex handoff-summary instruction.

When a model source receives replayed compaction history that was minted by a
native backend and cannot be decoded by codex-lb, the proxy MUST reject the request
with an actionable history-unavailable error rather than silently losing history.

#### Scenario: Source model summarizes through its normal Responses API

- **GIVEN** an enabled Responses-capable model source serves model `m`
- **WHEN** the HTTP Responses request for `m` ends with a terminal
  `compaction_trigger`
- **THEN** the selected source receives a normal streaming Responses request
  with the conversation's tools
- **AND** it does not receive the trigger

#### Scenario: Native opaque history switches to a source

- **GIVEN** input contains a native compaction item that codex-lb cannot decode
- **WHEN** the next request is routed to a model source
- **THEN** the client receives an actionable history-unavailable error
- **AND** it does not receive the opaque encrypted item

### Requirement: Responses Lite tool bundles
Model-source Responses forwarding SHALL merge the tools of `additional_tools` input items into `tools` by the rules of the Claude Responses Lite tool bundles requirement, remove the items from the input and remove the reserved `functions` namespace from recorded calls, because source models are advertised without Responses Lite. A request without bundles or calls under that namespace SHALL be forwarded unchanged. Source compaction SHALL treat the items like an ordinary turn does.

#### Scenario: OpenRouter after a Responses Lite model
- **WHEN** a Responses request to a source model carries `additional_tools` items
- **THEN** the source receives their tools in `tools` and no `additional_tools` item
