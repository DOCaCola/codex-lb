## Why

codex-lb redeems banked resets automatically shortly before they expire, but the weekly pace ignored them. On
2026-12-22 Andy Alpha, Andy Beta and DOCa Plus each held a reset credit expiring 16 to 18 hours before their own weekly
reset, so the pace planned with relief that much too late and never said how much quota the redemption would discard.

## What Changes

- While automatic redemption is on, the Codex and Claude weekly pace treats each banked reset that will be redeemed as a
  weekly reset at its expiry.
- The runway timeline and "Coming up" show that reset in place of the account's own later one, with the quota the recent
  burn leaves unused before it.

## Impact

- `resetEvents` entries gain `automaticAccountId` and `unusedCredits`.
- With automatic redemption off, the pace is unchanged.
