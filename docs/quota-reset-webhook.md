# Quota reset webhook

Configure the optional webhook in **Settings → Notifications → Quota reset webhook**. Choose
scheduled, unexpected or redeemed resets, enter an HTTP or HTTPS destination (including internal addresses), and optionally
set a signing secret. The feature is disabled by default. Use **Test delivery** and
the displayed delivery status to verify the destination.

The [quota-reset-webhook specification](../openspec/specs/quota-reset-webhook/spec.md)
defines the contract; [operational context](../openspec/specs/quota-reset-webhook/context.md)
describes detection limits and delivery behavior.

Codex tracks weekly and monthly resets by window duration. On weekly-only
plans the weekly limit can occupy the primary slot. A 5h refill still updates
the live quota bar and account availability. It produces no reset history,
chart marker or webhook, even when it coincides with a global reset.

For [announced resets](../openspec/specs/quota-reset-announcements/spec.md),
the weekly timer uses the estimate until rollout starts. Accounts still
waiting then show “any moment”. Each account returns to its regular timer
after its own reset. The 5h timer always uses the account's own reading.

Example JSON body (percentages represent quota **used**, not remaining):

```json
{
  "schema_version": 1,
  "event_id": "a-unique-event-uuid",
  "type": "quota.reset",
  "kind": "unexpected",
  "provider": "openai",
  "account_id": "opaque-local-account-id",
  "window": "secondary",
  "window_minutes": 10080,
  "used_percent_before": 95,
  "used_percent_after": 0,
  "previous_reset_at": "2026-09-29T12:00:00+00:00",
  "reset_at": "2026-09-29T12:00:00+00:00",
  "observed_at": "2026-09-26T12:00:00+00:00",
  "detected_at": "2026-09-26T12:00:01+00:00"
}
```

Test deliveries use `type: quota.test`. Receivers should deduplicate by `event_id`
and promptly return a 2xx response. A successful response means delivery was
accepted, not that downstream actions completed.

When signing is configured, verify `X-Webhook-Signature` as `sha256=` followed by
the hexadecimal HMAC-SHA256 of `X-Webhook-Timestamp + "." + raw_request_body`,
using the configured secret. Compare signatures in constant time and reject stale
timestamps (for example older than five minutes). Do not parse and reserialize the
JSON before verification. `X-Webhook-Id` matches `event_id`; retries retain the
same event ID/body but receive a fresh timestamp/signature.

URLs and secrets are encrypted at rest and omitted from ordinary settings responses.
Authorized operators load the saved destination into the masked URL input.
The eye button shows or hides it. Clearing the input and saving removes the
destination and disables delivery. Loading is audited and not cached.
The signing secret is never revealed; its removal button appears only when a
secret exists, and removal takes effect when saving.
Notifications contain no account email, authentication tokens or conversation data.
Operators need `ops:write` to change settings, enqueue tests or reveal the URL.
These notification operations do not require security-setting identity step-up.
