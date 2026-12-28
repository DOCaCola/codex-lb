## Why

Claude 5.5 on Antigravity answers 400 (`tool_choice: type "tool" and "any" are not supported for this model`) to a forced calling mode. It gives the same answer to a response schema, reportedly even without tools (OmniRoute #23896, PR #23909). The gateway sent both, so forced tool calls and structured output failed on those models.

## What Changes

- Models that reject forced tool use receive `required` and named tool choices as `auto`, as they already do on direct Claude accounts. `none` is unchanged.
- Their JSON schema goes into the system instruction instead of `responseMimeType` and `responseJsonSchema`. It is a request to the model, not enforced upstream.

Gemini and older Claude models are unchanged.

## Impact

- Specs: `antigravity-accounts`
- Code: `app/modules/antigravity/protocol.py`
