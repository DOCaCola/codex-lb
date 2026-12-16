# Account subscription end sort

## Why

Upstream #2829 added sorting the account list by subscription expiry. The fork already stores subscription end
dates for Codex, Claude and Antigravity accounts, but the providers table can't order by them, so the accounts
that are about to lapse are hard to spot among many.

## What Changes

- Two sort modes, "Subscription end (soonest)" and "Subscription end (latest)", order every provider group by
  its accounts' upcoming end dates.
- Accounts without an end date, or whose end has passed, sort last in both directions, consistent with
  projections, which ignore a passed end.
- Upstream's seller link is not ported; the per-account note covers it.
