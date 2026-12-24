## MODIFIED Requirements

### Requirement: Input recorded during a tool step follows its responses
Antigravity Responses projection SHALL treat assistant items that appear while
tool calls are pending as part of the same model step, in input order. The step's
function responses SHALL directly follow that step together, once the last of them
has appeared, and before any task input or unrelated output. A user message that
appears while tool calls are pending SHALL be held and placed in the user turn
after those responses, keeping held messages in input order. Calls still pending
at the end of the input MUST fail before dispatch with the parameter naming the
first pending call's input item.

#### Scenario: Goal-status notice recorded before a running call's result
- **WHEN** the input holds a call, a user notice, that call's result, then a user message
- **THEN** the function response follows the call and one user turn carries the notice and the message

#### Scenario: Subagent forked during parallel calls
- **WHEN** the input holds call A, call B, B's placeholder result, call C, C's placeholder result, then A's result
- **THEN** Google receives one model step with A, B and C, directly followed by all three function responses

#### Scenario: Task input directly after a result
- **WHEN** external task input directly follows a call's result
- **THEN** the function response follows the call and the task input follows the response
