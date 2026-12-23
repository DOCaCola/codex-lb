## Why

Upstream's account usage limits and encrypted account bundles were built for its Accounts page and its owner
handling. This fork lists accounts of every provider on the Providers page, and it already moves Codex chats off an
account whose quota is spent. Taken as they are, a chat whose account reaches its usage limit would only fail, and the
dialogs would not say which accounts and settings a bundle covers.

## What Changes

- A Codex chat whose account reaches its usage limit is asked to resend its history, as with a spent quota, and
  continues on another account. A turn that can move leaves the limited account's open connection by itself.
- The usage-limit editor is on the Settings tab of Codex accounts. The Providers list, the dashboard cards and the
  quota ring show the reserved share, and a notice says when the account serves again.
- Bundle export and import are offered for Codex accounts only, and the dialogs name the settings that are not carried.

## Impact

- Usage limits stay off by default; accounts without one route as before.
- Public routes, and turns bound by an input file, a turn-state owner or a proxy anchor, keep
  `account_usage_limit_reached`.
- A limit is a stop for routing whatever the credit policy or turbo mode of the account says.
- The bundle format stays upstream's version 1, so bundles move between both.
