## Why

Opus 5.6 and Sonnet 5.6 changed request rules: thinking has no off switch, forced tool choice is rejected, and their
signed thinking is readable only on the producing account. Anthropic also publishes which models read each other's
thinking, while compaction converted every other model's thinking to text and lost the cached prefix.

## What Changes

- Apply the published rules, limits and default efforts of Opus 5.6 and Sonnet 5.6.
- Send the lightest effort when a client disables reasoning on a model that always thinks.
- Keep signed thinking in a compaction whenever the selected model and account can read it.
- Treat Fable 5.2 and Mythos 5.2 thinking as account-bound, and use Haiku 5.5's published default effort.

## Impact

- Normal turns keep forwarding all signed thinking unchanged.
- Native Claude Code requests keep the thinking configuration they were sent with.
