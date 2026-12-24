## MODIFIED Requirements

### Requirement: Input recorded during a tool step follows its results
Translated Claude Responses over HTTP and WebSocket SHALL treat assistant items
that appear while tool calls are pending as part of the same assistant turn, in
input order. The step's tool results SHALL open the next user turn together, once
the last of them has appeared. A user message that appears while tool calls are
pending SHALL be held and placed after those results, in the same user turn,
keeping held messages in input order. Calls still pending at the end of the input
MUST fail before dispatch with the parameter naming the first pending call's input
item. Retained history SHALL NOT be mutated.

#### Scenario: Goal-status notice recorded before a running call's result
- **WHEN** the input holds a call, a user notice, that call's result, then a user message
- **THEN** Claude receives the tool_use, then one user turn with the tool_result, the notice and the message in that order

#### Scenario: Assistant step before the held input's results
- **WHEN** an assistant item appears after held input while its calls remain pending
- **THEN** it joins the assistant turn of those calls, and the held input follows their results

#### Scenario: Subagent forked during parallel calls
- **WHEN** the input holds call A, call B, B's placeholder result, call C, C's placeholder result, then A's result
- **THEN** Claude receives one assistant turn with A, B and C, then one user turn with all three results

#### Scenario: Held input whose call is never answered
- **WHEN** the input ends after a call and a user message without that call's result
- **THEN** the request fails before dispatch with the parameter naming the pending call
