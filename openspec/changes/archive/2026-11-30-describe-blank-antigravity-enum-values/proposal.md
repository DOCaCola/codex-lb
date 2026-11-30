## Why

Cloud Code rejects a function declaration whose enum contains an empty or whitespace-only string with HTTP 400
"enum[N]: cannot be empty" (CLIProxyAPI #8571), failing the whole request. The Antigravity tool-schema compiler copied
string enums unchanged.

## What Changes

- A string enum containing a blank value is not declared to Cloud Code; its full list of allowed values is written into
  the field's description, as for enums Gemini cannot express. The blank value stays a valid choice and the client still
  validates every call. Literal values are never rewritten.

## Impact

- Spec: `antigravity-accounts`.
- Code: `app/modules/antigravity/tool_schema.py`.
