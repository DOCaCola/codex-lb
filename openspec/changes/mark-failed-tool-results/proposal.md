## Why

Claude Code marks a failed tool with `is_error: true`. Our Messages translation
dropped that flag, and Responses tool outputs have no equivalent field, so an
OpenAI or OpenRouter model saw a failed command as an ordinary result. When the
output text does not itself say that it failed, the model can carry on as if the
tool had succeeded. sub2api #9811 reports the same defect; opencodex already
marks the text.

## What Changes

- The translated output of a failed tool starts with `[tool error]`, following
  opencodex. In a multi-part output the marker is a separate first part.
- Successful results are unchanged.

## Impact

- `app/core/messages/translate.py`.
- Tests: `tests/unit/test_messages_translation.py`.
- Conversations that already contain a failed tool miss the prompt cache once
  from that tool result on, because their translated history changes.
