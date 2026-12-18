# Claude inline tool additions

## Why

Codex records each change of its tool catalog as an `additional_tools` input item. We merge every bundle into
Claude's top-level `tools`, which come first in the prompt, so a tool added mid-conversation rewrites the whole
cached conversation (CLIProxyAPI issue #9039). Claude Code declares such tools in place, as `tool_addition`
blocks in a conversation system turn (`inline-tools-2026-09-15`), and CLIProxyAPI adopted the same projection
(4f105a7).

## What Changes

- Function, custom and namespaced tools that a bundle adds after the conversation started are declared in a
  system turn of their own at the bundle's position, on models that accept mid-conversation tool changes.
- The turn waits for the next user turn, like a developer message; a tool called before its turn can stand is
  declared at top level instead.
- Leading bundles, hosted tools and models without the capability (legacy system-reminder models, Sonnet 5) keep
  the top-level merge.
- Requests with an inline declaration send `mid-conversation-tool-changes-2026-07-01` and
  `inline-tools-2026-09-15`.
- A trailing declaration turn takes no cache breakpoint; the newest content-bearing system turn keeps it.
