"""Model capabilities shared by catalog and protocol projection.

Reasoning capabilities come from Claude's own model catalog when it reports
them; the policy table is the fallback for catalog entries stored before
capabilities were recorded. Dated snapshots of a known model inherit its policy.

Instruction placement follows CLIProxyAPI: only the listed legacy models reject
a mid-conversation ``system`` turn, and every other model, including future
ones, receives it.
"""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

# Every effort Claude's ``output_config.effort`` accepts, lightest first.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
# Budget-thinking models map these onto ``budget_tokens`` (see protocol).
BUDGET_LEVELS = ("low", "medium", "high", "max")
# Claude's API default effort is ``high`` except where listed here.
_API_DEFAULT_EFFORT = {
    "claude-opus-5-6": "medium",
    "claude-opus-5-5": "medium",
    "claude-sonnet-5-6": "medium",
    "claude-haiku-5-5": "medium",
}


@dataclass(frozen=True)
class ModelPolicy:
    adaptive_reasoning: bool = False
    budget_reasoning: bool = False

    @property
    def supports_reasoning(self) -> bool:
        return self.adaptive_reasoning or self.budget_reasoning


_POLICIES = {
    "claude-opus-5-6": ModelPolicy(adaptive_reasoning=True),
    "claude-sonnet-5-6": ModelPolicy(adaptive_reasoning=True),
    "claude-opus-5-5": ModelPolicy(adaptive_reasoning=True),
    "claude-sonnet-5-5": ModelPolicy(adaptive_reasoning=True),
    "claude-opus-5": ModelPolicy(adaptive_reasoning=True),
    "claude-sonnet-5": ModelPolicy(adaptive_reasoning=True),
    "claude-opus-4-6": ModelPolicy(adaptive_reasoning=True),
    "claude-sonnet-4-6": ModelPolicy(adaptive_reasoning=True),
    "claude-sonnet-4-5": ModelPolicy(budget_reasoning=True),
    "claude-haiku-4-5": ModelPolicy(budget_reasoning=True),
}

# Models that reject a mid-conversation ``system`` turn (CLIProxyAPI's
# claudeLegacySystemReminderModels, from captured native Claude Code traffic).
_LEGACY_SYSTEM_REMINDER_MODELS = frozenset(
    {
        "claude-3-5-haiku",
        "claude-3-5-haiku-latest",
        "claude-3-7-sonnet",
        "claude-3-7-sonnet-latest",
        "claude-haiku-4-5",
        "claude-opus-4",
        "claude-opus-4-1",
        "claude-opus-4-5",
        "claude-opus-4-6",
        "claude-opus-4-7",
        "claude-sonnet-4",
        "claude-sonnet-4-5",
        "claude-sonnet-4-6",
    }
)

# Models whose signed thinking Anthropic binds to the conversation prefix and
# tool list it was created under (CLIProxyAPI isClaudePreservedThinkingModel, 6db7d4b).
_PRESERVED_THINKING_MODELS = frozenset(
    {
        "claude-opus-5-6",
        "claude-opus-5-5",
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
    }
)
# These accept a block binding only with adaptive thinking; the others also with manual budgets.
_ADAPTIVE_ONLY_BINDING_MODELS = frozenset(
    {"claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5"}
)
# Models without an off switch for thinking: ``disabled``, ``enabled`` and ``between_tools`` are HTTP 400
# (Anthropic's thinking guide, read 2026-12-22; OpenCodex 39e39c7e5).
_ALWAYS_THINKING_MODELS = frozenset({"claude-opus-5-6", "claude-sonnet-5-6"})
# Models whose signed thinking Anthropic reads only on the producing account and drops silently elsewhere;
# thinking from every other model is readable on any account (preserved-thinking guide, read 2026-12-22).
_ACCOUNT_BOUND_THINKING_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-mythos-5-2",
        "claude-opus-5-6",
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    }
)
# Which other models read a model's signed thinking (same guide); Anthropic drops the block for every
# model not listed here. A model always reads its own.
_FABLE_5_2 = frozenset({"claude-fable-5-2", "claude-mythos-5-2"})
_FABLE_5_1 = frozenset({"claude-fable-5-1", "claude-mythos-5-1"})
_FABLE_5 = frozenset({"claude-fable-5", "claude-mythos-5"})
_OPUS_5_5_READERS = _FABLE_5_2 | _FABLE_5_1 | {"claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6"}
_SONNET_5_5_READERS = _FABLE_5_2 | {"claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5"}
_THINKING_READERS = {
    **dict.fromkeys(_FABLE_5_2, _FABLE_5_2 | {"claude-opus-5-6"}),
    **dict.fromkeys(_FABLE_5_1, _FABLE_5_2 | _FABLE_5_1),
    **dict.fromkeys(_FABLE_5, _FABLE_5_2 | _FABLE_5_1 | _FABLE_5),
    "claude-opus-5-5": _OPUS_5_5_READERS,
    "claude-opus-5": _OPUS_5_5_READERS | _FABLE_5,
    "claude-sonnet-5-6": frozenset({"claude-opus-5-6"}),
    "claude-sonnet-5-5": _SONNET_5_5_READERS,
    "claude-haiku-5-5": _SONNET_5_5_READERS,
}
# Opus 4.8, Sonnet 5 and every earlier model: any model reads their thinking.
_UNIVERSALLY_READ_THINKING_MODELS = _LEGACY_SYSTEM_REMINDER_MODELS | {"claude-opus-4-8", "claude-sonnet-5"}
# Models Claude Code asks for progress updates with ``thinking.display: "updates"`` when no display
# was chosen (CLIProxyAPI claudeModelUsesProgressDisplay, measured on Claude Code 2.1.321 in b4e7dbd).
_PROGRESS_DISPLAY_MODELS = frozenset(
    {
        "claude-opus-5-6",
        "claude-opus-5-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
        "claude-mythos-5-1",
        "claude-sonnet-5",
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    }
)
# Models that reject forced tool use (``tool_choice`` ``any`` or ``tool``) with HTTP 400; ``auto`` and ``none``
# remain valid (Anthropic's Claude 5.5 migration notes; CLIProxyAPI NormalizeClaudeToolChoice, issue #7000).
# Fable 5.1 and 5.2 reject it as well, Fable 5 accepts it (CLIProxyAPI PR #7623, live API 2026-11-17).
# The 5.6 models reject it too (CLIProxyAPI 0a50e349).
_UNFORCED_TOOL_CHOICE_MODELS = frozenset(
    {
        "claude-opus-5-6",
        "claude-opus-5-5",
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
    }
)


def _base_model(model: str) -> str:
    return re.sub(r"-\d{8}$", "", model.removeprefix("anthropic/"))


def served_model_substituted(requested: str, served: str) -> bool:
    """Whether Anthropic answered with another model than the one sent (agent-lb 554f733).

    Anthropic resolves an undated or ``-latest`` name to a dated snapshot of it; only a request
    that already names a snapshot must be answered by exactly that snapshot.
    """
    if served == requested:
        return False
    alias = requested.removesuffix("-latest")
    if _base_model(alias) != alias:
        return True
    return _base_model(served) != alias


def model_policy(model: str) -> ModelPolicy | None:
    return _POLICIES.get(_base_model(model))


def supports_mid_system(model: str) -> bool:
    """Whether the model accepts instructions as a mid-conversation ``system`` turn."""
    return _base_model(model) not in _LEGACY_SYSTEM_REMINDER_MODELS


def supports_inline_tools(model: str) -> bool:
    """Whether the model accepts tools declared in a mid-conversation ``system`` turn.

    Claude Code sends the mid-conversation tool changes beta to every model taking a system turn
    except Sonnet 5 (CLIProxyAPI 4f105a7, from captured Claude Code traffic).
    """
    return supports_mid_system(model) and _base_model(model) != "claude-sonnet-5"


def uses_progress_display(model: str) -> bool:
    """Whether the model writes progress updates that ``display: "updates"`` returns as readable text."""
    return _base_model(model) in _PROGRESS_DISPLAY_MODELS


# Responses ``reasoning.summary`` values; Codex sends ``auto`` unless configured otherwise.
REASONING_SUMMARIES = (None, "auto", "concise", "detailed", "none")


def summary_display(model: str, summary: object) -> Literal["updates", "summarized"] | None:
    """The thinking display a requested reasoning summary selects when the caller chose no display.

    Progress-update models keep ``updates`` unless a summary is asked for explicitly (OpenCodex #7728);
    other models return readable thinking for any requested summary.
    """
    if uses_progress_display(model):
        return "summarized" if summary in ("concise", "detailed") else "updates"
    return "summarized" if summary not in (None, "none") else None


def rejects_forced_tool_choice(model: str) -> bool:
    """Whether upstream rejects ``tool_choice`` ``any``/``tool`` for this model."""
    return _base_model(model) in _UNFORCED_TOOL_CHOICE_MODELS


def accepts_thinking_binding(model: str, thinking_type: object) -> bool:
    """Whether ``thinking.block_binding`` is valid for this model and thinking mode."""
    base = _base_model(model)
    if base not in _PRESERVED_THINKING_MODELS:
        return False
    return thinking_type == "adaptive" or (thinking_type == "enabled" and base not in _ADAPTIVE_ONLY_BINDING_MODELS)


def account_bound_thinking(model: str) -> bool:
    """Whether this model's signed thinking is readable only on the account that produced it."""
    return _base_model(model) in _ACCOUNT_BOUND_THINKING_MODELS


def reads_thinking(reader: str, producer: str) -> bool:
    """Whether ``reader`` can read signed thinking that ``producer`` created, on an account that may."""
    reader, producer = _base_model(reader), _base_model(producer)
    return (
        reader == producer
        or producer in _UNIVERSALLY_READ_THINKING_MODELS
        or reader in _THINKING_READERS.get(producer, frozenset())
    )


def always_thinks(model: str) -> bool:
    """Whether thinking cannot be switched off for this model."""
    return _base_model(model) in _ALWAYS_THINKING_MODELS


class CatalogCapabilities(BaseModel):
    """Reasoning capabilities Claude's ``/v1/models`` reports for one model."""

    model_config = ConfigDict(frozen=True)

    effort_levels: tuple[str, ...] = ()
    adaptive_thinking: bool = False
    budget_thinking: bool = False

    @model_validator(mode="before")
    @classmethod
    def from_catalog_tree(cls, value: object) -> object:
        # The API reports a nested tree with ``supported`` leaves; the flattened
        # form is what round-trips through stored account state.
        if not isinstance(value, dict) or not ({"effort", "thinking"} & value.keys()):
            return value

        def supported(node: object) -> bool:
            return isinstance(node, dict) and node.get("supported") is True

        effort = value.get("effort")
        thinking = value.get("thinking")
        types = thinking.get("types") if isinstance(thinking, dict) else None
        types = types if isinstance(types, dict) else {}
        return {
            # Levels the protocol does not know are dropped rather than forwarded.
            "effort_levels": tuple(
                level for level in EFFORT_LEVELS if supported(effort) and supported(effort.get(level))
            )
            if isinstance(effort, dict)
            else (),
            "adaptive_thinking": supported(types.get("adaptive")),
            "budget_thinking": supported(types.get("enabled")),
        }


@dataclass(frozen=True)
class ReasoningSpec:
    mode: Literal["adaptive", "budget"]
    levels: tuple[str, ...]
    default: str

    def effective_effort(self, effort: str) -> str | None:
        """The effort to send for a requested one, or None if it cannot be honored.

        Unsupported ``xhigh``/``max`` step down to ``high``; they are never
        escalated (``xhigh`` is not silently sent as the costlier ``max``).
        """
        if effort in self.levels:
            return effort
        if effort in ("xhigh", "max") and "high" in self.levels:
            return "high"
        return None


def reasoning_spec(model: str, capabilities: CatalogCapabilities | None) -> ReasoningSpec | None:
    """Reasoning a Claude model supports: catalog capabilities first, policy as fallback."""
    if capabilities is not None:
        if capabilities.adaptive_thinking and capabilities.effort_levels:
            mode: Literal["adaptive", "budget"] = "adaptive"
            levels = capabilities.effort_levels
        elif capabilities.budget_thinking:
            mode, levels = "budget", BUDGET_LEVELS
        else:
            return None
    else:
        policy = model_policy(model)
        if policy is None or not policy.supports_reasoning:
            return None
        mode = "adaptive" if policy.adaptive_reasoning else "budget"
        levels = BUDGET_LEVELS
    preferred = _API_DEFAULT_EFFORT.get(_base_model(model), "high") if mode == "adaptive" else "medium"
    default = preferred if preferred in levels else levels[0]
    return ReasoningSpec(mode=mode, levels=levels, default=default)
