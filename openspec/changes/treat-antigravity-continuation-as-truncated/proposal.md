## Why

Gemini 4 ends an answer that reached its output cap with the finish reason `CONTINUATION` (OmniRoute `d64f310d79`). The gateway did not know the reason and failed the turn after delivering its text.

## What Changes

- `CONTINUATION` ends the response as incomplete with `max_output_tokens`, like `MAX_TOKENS`.

## Impact

- Specs: `antigravity-accounts`
- Code: `app/modules/antigravity/responses.py`
