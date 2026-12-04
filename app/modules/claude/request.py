"""Project logical Messages history onto the versioned OAuth wire policy.

Always call with original history, never a previous projection. Keeping this
boundary explicit prevents compatibility prefixes becoming conversation state.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Literal

from app.core.types import JsonValue
from app.modules.claude.billing import billing_text
from app.modules.claude.caching import EXTENDED_CACHE_TTL_BETA
from app.modules.claude.capabilities import rejects_forced_tool_choice, supports_mid_system
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.profile import CLI_IDENTITY, MID_SYSTEM_BETA, RequestProfile


@dataclass(frozen=True)
class RequestProjection:
    body: dict[str, JsonValue]
    feature_betas: tuple[str, ...]
    transformations: tuple[str, ...]
    # Index in body["messages"] of the system turn holding relocated instructions.
    instruction_turn: int | None = None


def _system_blocks(value: JsonValue) -> list[JsonValue]:
    if value is None:
        return []
    if isinstance(value, str):
        return [{"type": "text", "text": value}] if value else []
    if not isinstance(value, list):
        raise ClaudeError("Claude system instructions must be text or an array of text blocks")
    if any(
        not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str)
        for block in value
    ):
        raise ClaudeError("Unsupported Claude system instruction block")
    return value


def has_native_identity(body: dict[str, JsonValue]) -> bool:
    blocks = _system_blocks(body.get("system"))
    # Claude Code's volatile billing marker must stay first: moving it into
    # the ordinary cached prefix changes every subsequent cache key. Identity
    # recognition still requires the software/OAuth signals in recognize_native.
    billing_first = billing_text(body.get("system")) is not None
    return billing_first or any(isinstance(block, dict) and block.get("text") == CLI_IDENTITY for block in blocks)


def project_request(
    logical: dict[str, JsonValue],
    profile: RequestProfile,
    *,
    endpoint: Literal["messages", "count_tokens"],
    translated: bool = False,
) -> RequestProjection:
    projection = _project_request(logical, profile, endpoint=endpoint, translated=translated)
    if not profile.native and _preserve_cache_ttl_order(logical, projection.body):
        return replace(projection, transformations=(*projection.transformations, "cache_ttl_order"))
    return projection


def unforce_tool_choice(body: dict[str, JsonValue]) -> bool:
    """Downgrade forced tool use to ``auto`` for models that reject it.

    Applies to native, translated and token-counting bodies alike, so a client
    asking for a forced call still gets a valid request with the same tools and
    parallelism control. Returns whether the body changed.
    """
    choice = body.get("tool_choice")
    model = body.get("model")
    if not isinstance(choice, dict) or choice.get("type") not in ("any", "tool") or not isinstance(model, str):
        return False
    if not rejects_forced_tool_choice(model):
        return False
    choice["type"] = "auto"
    choice.pop("name", None)
    return True


def _cache_controls(body: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    """Visit cache policy locations only, never opaque tool payloads."""
    blocks: list[JsonValue] = []
    for key in ("tools", "system"):
        value = body.get(key)
        if isinstance(value, list):
            blocks.extend(value)
    messages = body.get("messages")
    if isinstance(messages, list):
        for message in messages:
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                blocks.extend(content)
    controls = [block.get("cache_control") for block in blocks if isinstance(block, dict)]
    controls.append(body.get("cache_control"))
    return [control for control in controls if isinstance(control, dict)]


def cache_feature_betas(body: dict[str, JsonValue]) -> list[str]:
    controls = _cache_controls(body)
    betas = []
    if any(control.get("ttl") == "1h" for control in controls):
        betas.append(EXTENDED_CACHE_TTL_BETA)
    if any(control.get("scope") == "global" for control in controls):
        betas.append("prompt-caching-scope-2026-01-05")
    return betas


def cache_write_ttl(body: dict[str, JsonValue]) -> str | None:
    """The one cache lifetime all of this request's cache writes use; None when lifetimes are mixed or absent."""
    ttls = {control.get("ttl", "5m") for control in _cache_controls(body)}
    if ttls == {"5m"}:
        return "5m"
    return "1h" if ttls == {"1h"} else None


def _preserve_cache_ttl_order(logical: dict[str, JsonValue], body: dict[str, JsonValue]) -> bool:
    original = _cache_controls(logical)
    projected = _cache_controls(body)
    # Invalid caller policy belongs to upstream validation, not normalization.
    if any(control.get("type") != "ephemeral" or control.get("ttl", "5m") not in ("5m", "1h") for control in original):
        return False
    seen_short = False
    for control in original:
        if control.get("ttl", "5m") == "5m":
            seen_short = True
        elif seen_short:
            return False
    changed = False
    later_long = False
    for control in reversed(projected):
        if control.get("ttl") == "1h":
            later_long = True
        elif later_long:
            control["ttl"] = "1h"
            changed = True
    return changed


def _leading_user_run_end(messages: list[JsonValue], first_user: int) -> int:
    """Index after the run of user turns starting at ``first_user``.

    Anthropic accepts a content-bearing system turn only before an assistant
    turn or at the end of ``messages``, so relocated instructions must follow
    every user turn of the run. Effort directives (system turns with empty
    content and ``output_config``) are accepted at any position and do not
    end the run.
    """
    end = first_user + 1
    for message in messages[end:]:
        assert isinstance(message, dict)
        role = message.get("role")
        if role != "user" and not (role == "system" and message.get("content") == [] and "output_config" in message):
            break
        end += 1
    return end


def _project_request(
    logical: dict[str, JsonValue],
    profile: RequestProfile,
    *,
    endpoint: Literal["messages", "count_tokens"],
    translated: bool = False,
) -> RequestProjection:
    body = deepcopy(logical)
    if profile.native:
        return RequestProjection(body, (), ())
    blocks = _system_blocks(body.pop("system", None))
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ClaudeError("Claude requests require a nonempty messages array")
    # Conversation-positioned system turns (translated developer messages) need the same beta.
    system_turns: tuple[str, ...] = ()
    for message in messages:
        if not isinstance(message, dict):
            raise ClaudeError("Invalid Claude message")
        if message.get("role") == "system":
            system_turns = (MID_SYSTEM_BETA,)
    if endpoint == "messages":
        body["system"] = [{"type": "text", "text": CLI_IDENTITY}]
    if not blocks:
        return RequestProjection(body, system_turns, ("oauth_identity",) if endpoint == "messages" else ())

    model = body.get("model")
    if not isinstance(model, str):
        raise ClaudeError("Claude model is required")
    modern = supports_mid_system(model)

    # Server tool artifacts may bind the entire layout, not merely their own
    # signature bytes. Ordinary client tools named 'advisor' are not artifacts.
    for message in messages:
        assert isinstance(message, dict)
        content = message.get("content")
        if (
            not translated
            and isinstance(content, list)
            and any(
                isinstance(block, dict)
                and (
                    block.get("type") == "server_tool_use"
                    or str(block.get("type", "")).endswith("_tool_result")
                    and block.get("type") != "tool_result"
                )
                for block in content
            )
        ):
            raise ClaudeError("OAuth instruction relocation cannot alter server-tool history")

    if modern:
        # Insert after the leading run that starts with the first ordinary
        # user turn, never between an assistant tool call and its result. No
        # existing message/block is rewritten.
        first_user = next(
            (
                index
                for index, message in enumerate(messages)
                if isinstance(message, dict)
                and message.get("role") == "user"
                and not (
                    isinstance(content := message.get("content"), list)
                    and any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)
                )
            ),
            None,
        )
        if first_user is None:
            raise ClaudeError("OAuth instructions need an ordinary user turn before tool continuation")
        instruction_turn = _leading_user_run_end(messages, first_user)
        messages.insert(instruction_turn, {"role": "system", "content": blocks})
        return RequestProjection(
            body, (MID_SYSTEM_BETA,), ("oauth_identity", "mid_system_instructions"), instruction_turn
        )

    # Separate delimiter blocks preserve caller text and cache breakpoints
    # exactly. This intentionally lowers role authority, unlike modern system
    # turns; the selected transformation is explicit to diagnostics/tests.
    messages.insert(
        0,
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "<system-reminder>"},
                *blocks,
                {"type": "text", "text": "</system-reminder>"},
            ],
        },
    )
    return RequestProjection(body, system_turns, ("oauth_identity", "user_reminder_instructions"))
