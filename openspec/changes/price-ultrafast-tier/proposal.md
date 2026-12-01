# Price the Ultrafast service tier

## Why

Ultrafast requests, which turbo mode now sends, were billed at the Standard
rate. OpenAI publishes Ultrafast as 3x Standard for GPT-6.2 Astra and Sol and
6x for GPT-6 Astra and GPT-6.1 Sol, across input, cached input, cache writes
and output. opencodex and sub2api price it the same way, and LiteLLM's catalog,
one of our pricing sources, already publishes these rates.

## What Changes

- Read Ultrafast rates, including long-context rates, from LiteLLM
  `*_ultrafast` fields and models.dev `ultrafast` modes.
- Bill Ultrafast requests at those rates. Ultrafast replaces the Fast premium
  rather than stacking on it.
- An Ultrafast request without published rates for its context band stays
  unpriced, and the missing-cost repair fills it once the catalog publishes
  them.

## Impact

- Affected spec: `upstream-metadata`.
- Affected code: pricing model, catalog parsers and rate selection.
- The billable tier is unchanged: the tier actually sent, lowered only by a
  proven cheaper response tier.
