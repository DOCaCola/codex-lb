## Why

Compaction on OpenRouter and other OpenAI-compatible providers removed the conversation's tools from the summary request. Providers put tools ahead of the messages in the prompt, so the request missed the conversation's prompt cache: 8% of compaction input was cached in production, against 97% of all OpenRouter input. The request also lost the conversation's cache key, which OpenRouter uses to stay on the provider that holds the cache.

## What Changes

- Every model source receives the conversation's tools, tool bundles and prompt cache key with the summary request.
- Claude and Antigravity still receive the client's tool choice, because it is part of Claude's cached prefix. Other sources receive `tool_choice: "none"`.
- A summary that calls a tool anyway is still rejected.

## Impact

- Specs: `model-source-routing`. The requirement on terminal compaction also still described non-streaming requests and removed images; it now matches the behavior.
- Code: `app/modules/model_sources/compaction.py`, `app/modules/proxy/api.py`. No schema change.
