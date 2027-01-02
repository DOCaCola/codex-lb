"""Codex base instructions for routed (non-native) catalog rows.

Codex renders a catalog row's instruction template literally, so a routed row
without one would run with no Codex agent prompt at all. Routed rows instead
reuse the live native prompt of the model Codex treats as its default, with the
GPT identity neutralized so a Claude or OpenRouter model is not told it is a
GPT model. A source model that declares its own string ``base_instructions``
keeps them, including an explicitly empty prompt.

The catalog prompt stays model-neutral because Codex replays a parent's stored
instructions into subagents running other models (opencodex #5217). The
destination model is named at request time instead, where it is known.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from app.core.openai.client_version import parse_client_version
from app.core.openai.model_registry import UpstreamModel
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping

# Codex releases that read ``model_messages.instructions_template`` and consult the legacy
# ``base_instructions`` only without one. Earlier releases require the legacy field. The desktop
# app asks under its own 26.x version, and which field it reads is not known.
_TEMPLATE_CLIENT_VERSIONS = ((0, 147, 0), (1, 0, 0))

# Sub2API ``codexGPTIdentityPatterns``: covers "…an agent based on GPT-6.",
# "…a coding agent based on GPT-5." and "You are GPT-5.5 …" phrasings.
_GPT_IDENTITY_PATTERNS = (
    (re.compile(r",?\s*based on GPT-\d+(?:\.\d+)?(?:-[A-Za-z0-9]+)*"), ""),
    (re.compile(r"\bYou are GPT-\d+(?:\.\d+)?(?:-[A-Za-z0-9]+)*"), "You are Codex"),
)

# The neutral identity sentence ``neutralize_gpt_identity`` leaves behind.
_NEUTRAL_IDENTITY = re.compile(r"\bYou are Codex, (an agent|a coding agent)\.")


def native_instructions_template(model: UpstreamModel) -> str:
    """The instruction template Codex resolves for a native catalog row.

    ``model_messages.instructions_template`` is canonical; Codex promotes the
    legacy top-level ``base_instructions`` only when the template is absent.
    """
    messages = model.raw.get("model_messages")
    if is_json_mapping(messages):
        template = messages.get("instructions_template")
        if isinstance(template, str):
            return template
    return model.base_instructions


def client_reads_instructions_template(client_version: str | None) -> bool:
    version = parse_client_version(client_version)
    first, end = _TEMPLATE_CLIENT_VERSIONS
    return version is not None and first <= version < end


def without_repeated_instructions(entry: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The catalog entry without a ``base_instructions`` that only repeats its template."""
    messages = entry.get("model_messages")
    instructions = entry.get("base_instructions")
    if not instructions or not is_json_mapping(messages) or messages.get("instructions_template") != instructions:
        return dict(entry)
    return {key: value for key, value in entry.items() if key != "base_instructions"}


def neutralize_gpt_identity(instructions: str) -> str:
    for pattern, replacement in _GPT_IDENTITY_PATTERNS:
        instructions = pattern.sub(replacement, instructions)
    return instructions


def name_routed_identity(instructions: str, model_name: str) -> str:
    """Name the routed destination model in a Codex identity sentence.

    Handles both the neutral catalog prompt and a native GPT prompt a parent
    replayed into a routed subagent. Instructions without a Codex identity
    sentence are returned unchanged.
    """
    return _NEUTRAL_IDENTITY.sub(
        lambda match: f"You are Codex, {match.group(1)} running on {model_name}.",
        neutralize_gpt_identity(instructions),
    )


def routed_base_instructions(native_models: Iterable[UpstreamModel]) -> str | None:
    """Neutralized prompt of the default listed native model, if one has a prompt.

    Codex picks the lowest-priority listed model as its default; the slug
    breaks priority ties so every catalog build selects the same prompt.
    """
    candidates = sorted(
        (
            model
            for model in native_models
            if model.raw.get("visibility", "list") == "list" and native_instructions_template(model)
        ),
        key=lambda model: (model.priority, model.slug),
    )
    if not candidates:
        return None
    return neutralize_gpt_identity(native_instructions_template(candidates[0]))


def source_base_instructions(model: UpstreamModel, routed: str) -> str:
    """The source model's declared instructions, otherwise the neutral routed prompt."""
    declared = model.raw.get("base_instructions")
    return declared if isinstance(declared, str) else routed
