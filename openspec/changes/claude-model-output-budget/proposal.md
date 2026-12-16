# Claude model output budget

## Why

Translated Claude requests without a client output limit were capped at 64000 tokens. Thread 01a279e6 spent
all 64000 tokens of an Opus 5.5 high turn on adaptive thinking and ended with `max_tokens` before any visible
output, although Anthropic reports 128000 for that model. CLIProxyAPI defaults to the model's own maximum.

Claude log rows and Codex usage also never showed reasoning tokens: Anthropic reports them as
`output_tokens_details.thinking_tokens` (read by CLIProxyAPI, sub2api and opencodex), but we read
`reasoning_tokens`.

## What Changes

- An omitted translated output budget uses the resolved model maximum (discovery first, maintained metadata
  for absent fields). Explicit client budgets still apply within that maximum.
- The maintained Sonnet 4.6 output maximum is 128000, as discovery reports.
- `thinking_tokens` maps to reasoning tokens on logs and in Responses usage.
