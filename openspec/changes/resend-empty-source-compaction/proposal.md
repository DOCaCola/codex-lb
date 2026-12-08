## Why

A GLM 5.3 Flash compaction on 2026-12-07 spent all 1,556 output tokens on
reasoning and returned no summary text. codex-lb rejected it and sent the
client an error, the client retried, and the retry succeeded. Two defects
showed:

- The request log recorded the rejected attempt as `success`. The summary
  check ran above the dispatch's settlement, which had already settled the
  source's `response.completed` before the client received the error. Both
  the streamed answer and the compact endpoint had this.
- An empty summary surfaced to the client, although nothing had reached it
  yet and an immediate resend is cheap (the resend was 99.99% cached).

opencodex guards empty completions with one bounded resend before any output
is released; our Antigravity adapter follows the same design.

## What Changes

- The summary check becomes a projection below the dispatch's settlement, next
  to the continuation and chat projections. The settlement records what the
  client receives: a rejected summary is an `error` with the relayed code.
- A settlement whose source completed but whose client received a failure
  records the relayed failure's error code and message instead of the generic
  `model_source_response_invalid`. Charging its usage follows
  `charge-reported-usage`.
- A summarization turn that completes without summary text produces
  `model_source_compaction_empty` and is resent once to the same source; each
  attempt keeps its own request-log row. Other invalid summaries keep
  `model_source_compaction_invalid` and are not resent.

