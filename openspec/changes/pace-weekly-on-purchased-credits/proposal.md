## Why

Once a Codex account has used up its weekly quota it continues on purchased credits. Its usage percentage then stays at
100%, so the weekly pace measures no burn, shows no run-out time and says demand is unknown, although the recorded
credit balance shows both.

## What Changes

- The burn rate includes the purchased credits spent in the burn window.
- The run-out time, forecast and verdict count the purchased balance of accounts that run on credits.
- The weekly pace card shows that balance next to the weekly quota left.

The balance of an account that still has quota stays out, so the pace keeps warning before the quota is used up.
Headroom percentage, schedule and lapsing quota continue to describe the weekly quota alone.

## Impact

- Weekly pace calculation and response (two added fields), dashboard weekly pace card.
- The ChatGPT pool's pace in the usage snapshot for clients follows the same calculation.
- Claude and Antigravity paces are unchanged. No schema change and no additional upstream requests.
