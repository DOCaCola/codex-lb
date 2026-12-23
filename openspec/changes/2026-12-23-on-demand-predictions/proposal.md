## Why

Composer predictions are offered only for native OpenAI models. Every prediction re-reads the whole chat, so starting
them unasked on Claude, OpenRouter or Antigravity models would by default spend quota or credit on suggestions nobody
wanted. A prediction the user asks for is worth that cost, and the desktop app needs to know which models allow it.
Which models are worth predicting for is the operator's call: they may accept the cost on a provider model, or want no
predictions on an expensive native one.

Two gaps would make those predictions misleading or expensive. Provider models over WebSocket read the prediction label
from the connection's handshake, which can predate the prediction. A Claude or Antigravity fork may also start on another
account than its chat, without the chat's prompt cache.

## What Changes

- Advertise `composer_predictions_manual` with the models that predict only on request; by default the Claude,
  OpenRouter and Antigravity chat models.
- Add a Predictions setting per model on Settings > Models: Default, Automatic, On demand or Off.
- Label requested predictions separately in the request log.
- Read each turn's own Codex metadata on provider paths, as native requests already do.
- Start a forked thread on its source thread's Claude or Antigravity account.

## Impact

- Without operator choices `composer_predictions` still lists only native models. The document's shape is unchanged.
- The setting is server-wide, within each API key's models. It informs clients; codex-lb does not refuse predictions.
- A redirected model follows the model that serves it, so a native model redirected to Claude no longer predicts
  automatically by default.
- New table `model_prediction_modes`, holding only the models the operator changed.
- Fork routing applies to every fork that declares its source thread, including side chats.
- OpenRouter accounts have no conversation affinity to inherit, so forks there rotate like any other request.
- Builds on the `codex-lb-usage-snapshot` capability text and must be archived after it.
