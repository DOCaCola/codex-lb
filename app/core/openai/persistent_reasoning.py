"""Persistent mode: GPT-6.3 Astra's long-running effort level.

The catalog lists the mode as the effort ``persistent``; the Codex client sends it as
``reasoning.effort: "disabled"`` and drives it with its own harness (catalog
``persistent_instructions`` and ``persistent_turn_budget``, local clock tools). The
harness arrived in Codex 0.177. codex-lb never rewrites the wire value: it names the
mode only where operators read or configure policy.
"""

from __future__ import annotations

import re

from app.core.openai.model_registry import UpstreamModel
from app.core.utils.json_guards import is_json_mapping

PERSISTENT_EFFORT = "persistent"
PERSISTENT_WIRE_EFFORT = "disabled"
PERSISTENT_MIN_CLIENT_VERSION = (0, 177, 0)

_CLIENT_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def model_offers_persistent(model: UpstreamModel | None) -> bool:
    return model is not None and any(level.effort == PERSISTENT_EFFORT for level in model.supported_reasoning_levels)


def operator_reasoning_effort(model: UpstreamModel | None, effort: str | None) -> str | None:
    """The effort as operators name it: wire ``disabled`` is Persistent on models offering it."""
    if effort == PERSISTENT_WIRE_EFFORT and model_offers_persistent(model):
        return PERSISTENT_EFFORT
    return effort


def client_supports_persistent(client_version: str | None) -> bool:
    """Whether a Codex client (``client_version`` catalog query) has the Persistent harness."""
    match = _CLIENT_VERSION_RE.match(client_version or "")
    return match is not None and tuple(int(part) for part in match.groups()) >= PERSISTENT_MIN_CLIENT_VERSION


def persistent_harness_complete(model: UpstreamModel) -> bool:
    """Whether the catalog entry carries the instructions and turn budget the client needs."""
    messages = model.raw.get("model_messages")
    if not is_json_mapping(messages):
        return False
    instructions = messages.get("persistent_instructions")
    budget = messages.get("persistent_turn_budget")
    seconds = budget.get("budget_seconds") if is_json_mapping(budget) else None
    return (
        isinstance(instructions, str)
        and bool(instructions.strip())
        and isinstance(seconds, int)
        and not isinstance(seconds, bool)
        and seconds > 0
    )
