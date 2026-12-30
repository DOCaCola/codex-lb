## Why

Codex accounts keep working on purchased credits once their quota is used up. The dashboard shows the balance, but not
that credits are being spent today or how many.

## What Changes

- The Codex card footer adds the purchased credits spent since the browser's midnight, only on days that spent any.
- The dashboard overview accepts the start of the client's day and reports each account's credits spent since then.

The amount is the sum of the drops between the credit balances already recorded with usage readings. It covers the
whole ChatGPT account, so it cannot be split by API key or conversation.

## Impact

- Dashboard overview API, usage history repository, Codex dashboard card.
- No schema change and no additional upstream requests.
