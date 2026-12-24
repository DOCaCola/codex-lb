"""Explicit Responses → Messages projection and reversible client tools."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from typing import cast

from app.core.openai.additional_tools import (
    ADDITIONAL_TOOLS,
    client_tool_namespace,
    first_conversation_index,
    split_responses_tools,
)
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.external_task_input import is_external_task_input, task_metadata_complete
from app.core.openai.tool_argument_encryption import declares_encrypted_arguments
from app.core.types import JsonValue
from app.core.utils.request_id import get_request_id
from app.modules.claude.capabilities import (
    EFFORT_LEVELS,
    REASONING_SUMMARIES,
    ReasoningSpec,
    always_thinks,
    rejects_forced_tool_choice,
    summary_display,
    supports_inline_tools,
    supports_mid_system,
)
from app.modules.claude.code_mode import CODE_MODE_EXEC, code_mode_contract
from app.modules.claude.search import deferred_search, search_replay, search_tool
from app.modules.claude.tool_names import ClaudeToolNames, ToolIdentity
from app.modules.claude.tool_schema import adapt_tool_schema

logger = logging.getLogger(__name__)

# Anthropic accepts tool_use IDs matching ``^[a-zA-Z0-9_-]+$``. Histories from
# other providers can carry call IDs outside that alphabet.
_WIRE_CALL_ID = re.compile(r"[A-Za-z0-9_-]+")
_ENCODED_CALL_ID_PREFIX = "cxlb_tid_v1_"
# Claude Code sends this beta while tool search defers tools (CLIProxyAPI claudeBodyUsesAdvancedToolUse).
ADVANCED_TOOL_USE_BETA = "advanced-tool-use-2025-11-20"
THINKING_DISPLAY_UPDATES_BETA = "thinking-display-updates-2026-08-18"
# Claude Code declares tools added mid-conversation in place with these (CLIProxyAPI 4f105a7).
MID_CONVERSATION_TOOL_CHANGES_BETA = "mid-conversation-tool-changes-2026-07-01"
INLINE_TOOLS_BETA = "inline-tools-2026-09-15"
# Anthropic keeps the prompt cache when deferred tools are added, but not when a request goes from no
# deferred tool to one, and the advanced-tool-use beta follows the first deferred tool. A search-capable
# request therefore declares this never-referenced deferred tool from its first turn, so each discovery
# only appends (CLIProxyAPI responsesDeferredAnchorJSON). Client tools never take a lower snake_case
# wire name (see tool_names.claude_code_name), so it cannot collide with one.
DEFERRED_ANCHOR_NAME = "tool_search_deferred_anchor"


def _deferred_anchor() -> dict[str, JsonValue]:
    return {
        "name": DEFERRED_ANCHOR_NAME,
        "description": "Placeholder that is never loaded; tool search returns the real tools.",
        "input_schema": {"type": "object", "properties": {}},
        "defer_loading": True,
    }


def defers_tools(body: dict[str, JsonValue]) -> bool:
    tools = body.get("tools")
    return isinstance(tools, list) and any(isinstance(tool, dict) and tool.get("defer_loading") for tool in tools)


def inlines_tools(body: dict[str, JsonValue]) -> bool:
    """Whether a system turn of the request declares a tool in place."""
    messages = body.get("messages")
    return isinstance(messages, list) and any(
        isinstance(message, dict)
        and message.get("role") == "system"
        and isinstance(content := message.get("content"), list)
        and any(isinstance(block, dict) and block.get("type") == "tool_addition" for block in content)
        for message in messages
    )


def _tool_addition(declaration: JsonValue) -> JsonValue:
    return {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": declaration}}


def _declared_name(declaration: JsonValue) -> JsonValue:
    return cast(dict[str, JsonValue], declaration)["name"]


def _wire_call_id(call_id: str) -> str:
    """Deterministic, injective Claude wire form of a Responses ``call_id``.

    IDs Anthropic accepts pass unchanged unless they carry the reserved prefix;
    every other ID is the prefix plus its base64url encoding. The two images
    are disjoint, so distinct call IDs never share a wire ID. Claude's own IDs
    pass unchanged, so its replies need no reverse mapping.
    """
    if _WIRE_CALL_ID.fullmatch(call_id) and not call_id.startswith(_ENCODED_CALL_ID_PREFIX):
        return call_id
    return _ENCODED_CALL_ID_PREFIX + base64.urlsafe_b64encode(call_id.encode()).rstrip(b"=").decode()


def _unsigned_open_turn(messages: list[JsonValue]) -> bool:
    """Whether the open tool-use turn lacks the leading thinking manual mode requires."""
    turn = cast(list[dict[str, list[dict[str, JsonValue]]]], messages)
    start = next(
        (
            index + 1
            for index in range(len(turn) - 1, -1, -1)
            if turn[index]["role"] == "user"
            and not any(block.get("type") == "tool_result" for block in turn[index]["content"])
        ),
        0,
    )
    first = next((message for message in turn[start:] if message["role"] == "assistant"), None)
    return first is not None and first["content"][0].get("type") not in ("thinking", "redacted_thinking")


def _tool_output_error(
    reason: str, *, index: int, kind: str, item: dict[str, JsonValue], pending_count: int
) -> ClientPayloadError:
    call_id = item.get("call_id")
    fingerprint = hashlib.sha256(call_id.encode()).hexdigest()[:12] if isinstance(call_id, str) else None
    logger.warning(
        "claude_tool_output_rejected request_id=%s reason=%s item_index=%d output_kind=%s "
        "call_id_hash=%s pending_count=%d call_id_type=%s task_metadata_complete=%s",
        get_request_id(),
        reason,
        index,
        kind,
        fingerprint,
        pending_count,
        type(call_id).__name__ if "call_id" in item else "missing",
        task_metadata_complete(item),
    )
    return invalid(f"Invalid Claude tool output: {reason}", f"input[{index}].call_id")


def invalid(message: str, param: str = "input") -> ClientPayloadError:
    return ClientPayloadError(message, param=param, code="unsupported_parameter")


_GRAMMAR_SYNTAXES = frozenset({"lark", "regex"})
_TOOL_CHOICE_DIRECTIVES = ("auto", "none", "required")
# The only sampling values Anthropic accepts while thinking is on, one of them per request (sub2api #9630).
_THINKING_SAMPLING = {"temperature": 1, "top_p": 0.99}


def _tool_choice_directive(choice: JsonValue) -> JsonValue:
    """Collapse object-form directives such as ``{"type": "none"}`` to their string form."""
    if isinstance(choice, dict) and choice.get("type") in _TOOL_CHOICE_DIRECTIVES:
        if len(choice) != 1:
            raise invalid("Unsupported tool choice", "tool_choice")
        return choice["type"]
    return choice


def _custom_tool_input_schema(tool: dict[str, JsonValue], *, param: str) -> dict[str, JsonValue]:
    """Claude schema for a Responses custom tool's single raw-text input.

    Claude cannot constrain decoding to a grammar, so a grammar format becomes
    the input's documented contract. The client still owns validation: Codex
    parses every freeform input (apply_patch included) and returns a
    non-conforming one to the model as a tool error.
    """
    custom_format = tool.get("format")
    description = "Raw text passed verbatim to the tool."
    if custom_format is not None:
        if not isinstance(custom_format, dict):
            raise invalid("Invalid custom tool format", f"{param}.format")
        kind = custom_format.get("type")
        if kind == "grammar":
            syntax = custom_format.get("syntax")
            definition = custom_format.get("definition")
            if syntax not in _GRAMMAR_SYNTAXES or not isinstance(definition, str) or not definition:
                raise invalid("Custom tool grammar requires a lark or regex definition", f"{param}.format")
            description += f" It must match this {syntax} grammar:\n{definition}"
        elif kind != "text":
            raise invalid(f"Unsupported custom tool format: {kind}", f"{param}.format")
    return {
        "type": "object",
        "properties": {"input": {"type": "string", "description": description}},
        "required": ["input"],
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class MessagesProjection:
    body: dict[str, JsonValue]
    tools: ClaudeToolNames
    search_enabled: bool = False
    # Deferred searches this request resumes, by call ID: their search item ID and call.
    deferred_searches: dict[str, tuple[str, dict[str, JsonValue]]] = dataclass_field(default_factory=dict)


@dataclass(frozen=True)
class _DeferredSearch:
    item_id: str
    call: dict[str, JsonValue]
    # The assistant turn holding the call, identified by object.
    message: dict[str, JsonValue]


@dataclass
class _PendingSystem:
    """System content waiting for a turn boundary: instruction text, or the declarations of one tool bundle."""

    tools: bool
    content: list[JsonValue]


def _tool_references(tools: ClaudeToolNames, loaded: list[ToolIdentity], *, in_result: bool) -> list[JsonValue]:
    """A client tool search result as the ``tool_reference`` blocks Claude expands into loaded tools.

    Anthropic's custom tool search returns references, not definitions: the referenced tools are
    declared deferred, outside the cached prompt prefix, so loading them keeps the cache intact.
    References exist only inside tool results; elsewhere the result is named in text.
    """
    if not loaded:
        return [{"type": "text", "text": "No matching tools found."}]
    names = [tools.wire_name(identity) for identity in loaded]
    if not in_result:
        return [{"type": "text", "text": "Loaded tools: " + ", ".join(names)}]
    return [{"type": "tool_reference", "tool_name": name} for name in names]


def _content(value: JsonValue) -> list[JsonValue]:
    """Project Responses content; Claude rejects empty and whitespace-only text blocks."""
    if isinstance(value, str):
        return [{"type": "text", "text": value}] if value.strip() else []
    if not isinstance(value, list):
        raise invalid("Message content must be text or an array")
    result: list[JsonValue] = []
    for part in value:
        if not isinstance(part, dict):
            raise invalid("Invalid message content block")
        kind = part.get("type")
        if kind in ("input_text", "output_text", "text") and isinstance(part.get("text"), str):
            if cast(str, part["text"]).strip():
                result.append({"type": "text", "text": part["text"]})
        elif kind == "input_image" and isinstance(part.get("image_url"), str):
            url = cast(str, part["image_url"])
            if url.startswith("data:"):
                prefix, separator, data = url.partition(",")
                if not separator or not prefix.endswith(";base64"):
                    raise invalid("Claude image data must be base64 encoded")
                media = prefix[5:-7]
                if media not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
                    raise invalid("Unsupported Claude image media type")
                try:
                    base64.b64decode(data, validate=True)
                except ValueError as exc:
                    raise invalid("Invalid base64 image") from exc
                result.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            elif url.startswith("https://"):
                result.append({"type": "image", "source": {"type": "url", "url": url}})
            else:
                raise invalid("Claude images require HTTPS URLs or base64 data")
        else:
            raise invalid(f"Unsupported Claude input content type: {kind}")
    return result


def project_responses(
    payload: dict[str, JsonValue],
    *,
    max_output_tokens: int,
    reasoning: ReasoningSpec | None,
    restore_reasoning: Callable[[str], dict[str, JsonValue]] | None = None,
) -> MessagesProjection:
    if payload.get("previous_response_id") or payload.get("conversation"):
        raise invalid("Claude continuation must be expanded before protocol conversion", "previous_response_id")
    for field in ("audio", "modalities", "background"):
        if payload.get(field):
            raise invalid(f"Claude does not support Responses {field}", field)
    if payload.get("service_tier") not in (None, "auto", "default"):
        raise invalid("Claude OAuth cannot select an OpenAI billing service tier", "service_tier")
    if payload.get("truncation") not in (None, "disabled"):
        raise invalid("Claude does not support automatic Responses input truncation", "truncation")
    instructions = payload.get("instructions")
    system: list[JsonValue] = []
    if instructions is not None:
        if not isinstance(instructions, str):
            raise invalid("Claude instructions must be text", "instructions")
        if instructions.strip():
            system.append({"type": "text", "text": instructions})
    tools = ClaudeToolNames()
    declarations: list[JsonValue] = []

    def declare(
        tool: JsonValue,
        namespace: str | None = None,
        *,
        param: str,
        loaded: list[ToolIdentity] | None = None,
        target: list[JsonValue] | None = None,
    ) -> None:
        """Declare a client tool; ``loaded`` collects the tools a tool search result loads instead.

        A declaration goes to ``target`` instead of the top-level tools when given.
        """
        if not isinstance(tool, dict):
            raise invalid("Invalid Claude tool declaration", "tools")
        kind = tool.get("type")
        if kind == "tool_search":
            if namespace is not None or loaded is not None:
                raise invalid("Tool search cannot be namespaced or loaded by a search", param)
            if tool.get("execution") != "client":
                raise invalid("Claude supports only client-executed tool search", f"{param}.execution")
            identity = ToolIdentity("tool_search", None, False, search=True)
            if identity in tools:
                raise invalid("Duplicate tool search declaration", param)
            schema = tool.get("parameters")
            if not isinstance(schema, dict):
                raise invalid("Tool search requires a JSON object schema", f"{param}.parameters")
            schema, arguments = adapt_tool_schema(schema, tool_name="tool_search", param=f"{param}.parameters")
            identity = replace(identity, arguments=arguments)
            declarations.append(
                {"name": tools.add(identity), "description": tool.get("description", ""), "input_schema": schema}
            )
            return
        if kind in ("web_search", "web_search_preview"):
            if namespace is not None or loaded is not None:
                raise invalid("Hosted search cannot be namespaced or loaded by a search", "tools")
            declaration = search_tool(tool)
            if declaration is not None:
                if any(isinstance(t, dict) and t.get("name") == "web_search" for t in declarations):
                    raise invalid("Duplicate web search declaration", "tools")
                declarations.append(declaration)
            return
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("Tool name is required", "tools")
        if kind == "namespace":
            nested = tool.get("tools")
            if namespace is not None or not isinstance(nested, list):
                raise invalid("Invalid tool namespace", "tools")
            # Codex treats the reserved functions namespace as none (ToolRouter::build_tool_call).
            member_namespace = client_tool_namespace(name)
            for index, child in enumerate(nested):
                if member_namespace is None and isinstance(child, dict) and child.get("type") == "namespace":
                    raise invalid("Invalid tool namespace", "tools")
                declare(child, member_namespace, param=f"{param}.tools[{index}]", loaded=loaded, target=target)
            return
        if kind not in ("function", "custom"):
            raise invalid(f"Unsupported Claude tool type: {kind}", "tools")
        identity = ToolIdentity(name, namespace, kind == "custom")
        if identity in tools:
            if loaded is not None:
                # Searches load tools again that earlier results or the request already declared.
                loaded.append(tools.identity(identity))
                return
            raise invalid("Duplicate tool identity", "tools")
        schema: JsonValue = (
            tool.get("parameters") if kind == "function" else _custom_tool_input_schema(tool, param=param)
        )
        if not isinstance(schema, dict):
            raise invalid(f"Tool '{name}' requires a JSON object schema", f"{param}.parameters")
        if kind == "function":
            encrypted_arguments = declares_encrypted_arguments(schema)
            schema, arguments = adapt_tool_schema(
                schema,
                tool_name=f"{namespace}.{name}" if namespace else name,
                param=f"{param}.parameters",
            )
            identity = replace(identity, arguments=arguments, encrypted_arguments=encrypted_arguments)
        wire_name = tools.add(identity)
        declaration: dict[str, JsonValue] = {
            "name": wire_name,
            "description": tool.get("description", ""),
            "input_schema": schema,
        }
        if loaded is not None:
            loaded.append(identity)
            if searchable:
                declaration["defer_loading"] = True
        (declarations if target is None else target).append(declaration)

    raw_input = payload.get("input", [])
    if isinstance(raw_input, str):
        items: list[JsonValue] = [{"role": "user", "content": raw_input}]
    elif isinstance(raw_input, list):
        items = raw_input
    else:
        raise invalid("Responses input must be text or an array")
    raw_tools = payload.get("tools", [])
    if not isinstance(raw_tools, list):
        raise invalid("Tools must be an array", "tools")
    # Responses Lite history carries tool declarations as additional_tools items. Client tools added
    # after the conversation started are declared in place where the model accepts that, so adding a
    # tool leaves the cached prompt before it unchanged.
    model = str(payload.get("model", ""))
    inline_from = first_conversation_index(items) if supports_inline_tools(model) else len(items)
    raw_tools, added_tools = split_responses_tools(raw_tools, items, inline_from=inline_from)
    # Loaded tools stay deferred behind the search tool. A request without one (a tool-less
    # compaction) declares them as ordinary tools: Claude rejects a request whose tools are all deferred.
    searchable = any(isinstance(tool, dict) and tool.get("type") == "tool_search" for tool in raw_tools)
    for index, tool in enumerate(raw_tools):
        declare(tool, param=f"tools[{index}]")
    inline_tools: dict[int, list[JsonValue]] = {}
    for index, added in added_tools.items():
        inline_tools[index] = []
        for tool in added:
            declare(tool, param=f"input[{index}].tools", target=inline_tools[index])
    # Inline declarations that cannot stand in place join the top-level tools here.
    top_level_end = len(declarations)
    promoted: list[JsonValue] = []
    if searchable:
        declarations.append(_deferred_anchor())
    contract = code_mode_contract(tools)
    if contract is not None:
        system.append({"type": "text", "text": contract})
    # Every tool a search loaded is declared, in history order, before the conversation refers to it.
    search_results: dict[int, list[ToolIdentity]] = {}
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get("type") == "tool_search_output":
            loaded_tools = item.get("tools")
            if not isinstance(loaded_tools, list):
                raise invalid("Tool search output requires a tools array", f"input[{index}].tools")
            search_results[index] = []
            for position, tool in enumerate(loaded_tools):
                declare(tool, param=f"input[{index}].tools[{position}]", loaded=search_results[index])
    messages: list[JsonValue] = []
    # Developer/system messages that follow conversation content keep their position, so a new
    # instruction extends the cached prefix instead of rewriting it from the first turn. Claude
    # accepts a system turn only right after a user turn and before an assistant turn or the end,
    # so each one waits for the next such boundary. Models without mid-conversation system turns
    # receive it as a reminder closing the preceding user turn. A tool bundle's declarations wait
    # the same way, as a system turn of their own.
    system_turns = supports_mid_system(model)
    pending_system: list[_PendingSystem] = []
    # Open tool calls by call_id, mapped to the index of their input item.
    pending: dict[str, int] = {}
    # Claude cannot answer before it has every result of a step, so items recorded while a call is
    # open belong to that step. A forked subagent inherits its parent's running calls with each
    # placeholder result directly after its call, and a real result after the later calls. The
    # step's results therefore wait for the last one and open the next user turn together.
    results: list[JsonValue] = []
    # Codex records input that arrives while a tool runs (a goal-status notice, steering) where it
    # arrived, so it can precede that call's result. It closes the result turn, in its own order.
    held: list[JsonValue] = []

    def open_call_param() -> str:
        return f"input[{min(pending.values())}]"

    def place_system() -> None:
        if not pending_system or not isinstance(messages[-1], dict) or messages[-1].get("role") != "user":
            return
        for turn in pending_system:
            if turn.tools:
                messages.append({"role": "system", "content": [_tool_addition(tool) for tool in turn.content]})
            elif system_turns:
                messages.append({"role": "system", "content": turn.content})
            else:
                content = messages[-1]["content"]
                assert isinstance(content, list)
                content.extend(
                    [
                        {"type": "text", "text": "<system-reminder>"},
                        *turn.content,
                        {"type": "text", "text": "</system-reminder>"},
                    ]
                )
        pending_system.clear()

    def promote_called(content: list[JsonValue]) -> None:
        """Declare at top level the waiting tools an assistant turn calls before their system turn can stand."""
        called = {block.get("name") for block in content if isinstance(block, dict) and block.get("type") == "tool_use"}
        for turn in pending_system:
            if turn.tools:
                promoted.extend(tool for tool in turn.content if _declared_name(tool) in called)
                turn.content = [tool for tool in turn.content if _declared_name(tool) not in called]
        pending_system[:] = [turn for turn in pending_system if turn.content]

    def append(role: str, content: list[JsonValue]) -> None:
        if role == "assistant":
            place_system()
            promote_called(content)
        if messages and isinstance(messages[-1], dict) and messages[-1].get("role") == role:
            previous = messages[-1]["content"]
            assert isinstance(previous, list)
            previous.extend(content)
        else:
            messages.append({"role": role, "content": content})

    call_ids = {
        call_id
        for item in items
        if isinstance(item, dict)
        and item.get("type") in ("function_call", "custom_tool_call", "tool_search_call")
        and isinstance(call_id := item.get("call_id"), str)
    }
    seen_calls: set[str] = set()
    # Code-mode ``notify()`` adds outputs to an exec call after its own result
    # (codex-rs code_mode/delegate.rs). They extend that call's tool_result.
    exec_calls: set[str] = set()
    exec_results: dict[str, dict[str, JsonValue]] = {}

    def notify(call_id: str, content: list[JsonValue]) -> None:
        """Place a code-mode notification for an answered exec call.

        Codex queues it as pending input, so it follows every result of its step. While the
        call's tool_result is still in the open result turn it joins that result; after a later
        assistant step (a ``wait`` cycle) it is labelled context closing the newest result turn.
        """
        if not content:
            return
        result = exec_results[call_id]
        last = messages[-1]
        assert isinstance(last, dict)
        blocks = last["content"]
        assert isinstance(blocks, list)
        open_result = last["role"] == "user" and all(
            isinstance(block, dict) and block.get("type") == "tool_result" for block in blocks
        )
        if open_result and any(block is result for block in blocks):
            output = result["content"]
            assert isinstance(output, list | str)
            result["content"] = [*output, *content] if output else content
            return
        label = f"[Later exec output: tool_use_id={result['tool_use_id']}]"
        append("user", [{"type": "text", "text": label}, *content])

    search_items: set[str] = set()
    deferred: dict[str, _DeferredSearch] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise invalid("Invalid Responses input item")
        kind = item.get("type", "message")
        if kind == ADDITIONAL_TOOLS:
            added = inline_tools.get(index)
            if added:
                if messages:
                    pending_system.append(_PendingSystem(True, list(added)))
                else:
                    promoted.extend(added)
            continue
        if kind == "message":
            role = item.get("role")
            content = _content(item.get("content"))
            if role in ("system", "developer"):
                if not messages:
                    system.extend(content)
                elif content:
                    if pending_system and not pending_system[-1].tools:
                        pending_system[-1].content.extend(content)
                    else:
                        pending_system.append(_PendingSystem(False, content))
            elif isinstance(role, str) and role in ("user", "assistant"):
                if not content:
                    # Codex replays empty messages; Claude rejects a message without content.
                    continue
                if pending and role == "user":
                    held.extend(content)
                    continue
                append(role, content)
            else:
                raise invalid("Unsupported message role")
        elif kind in ("function_call", "custom_tool_call"):
            name, namespace, call_id = item.get("name"), item.get("namespace"), item.get("call_id")
            if (
                not isinstance(name, str)
                or not isinstance(call_id, str)
                or not call_id
                or (namespace is not None and not isinstance(namespace, str))
            ):
                raise invalid("Tool calls require a name and call_id")
            if call_id in seen_calls:
                raise invalid("Duplicate tool call_id")
            identity = tools.identity(ToolIdentity(name, client_tool_namespace(namespace), kind == "custom_tool_call"))
            if identity.key == CODE_MODE_EXEC.key:
                exec_calls.add(call_id)
            if identity.custom:
                arguments: JsonValue = {"input": item.get("input")}
                if not isinstance(item.get("input"), str):
                    raise invalid("Custom tool input must be text")
            else:
                raw = item.get("arguments")
                if not isinstance(raw, str):
                    raise invalid("Function arguments must be JSON text")
                try:
                    arguments = json.loads(raw)
                except ValueError as exc:
                    raise invalid("Invalid function arguments") from exc
                if not isinstance(arguments, dict):
                    raise invalid("Function arguments must encode an object")
                if identity.arguments is not None:
                    arguments = identity.arguments.encode(arguments)
            append(
                "assistant",
                [
                    {
                        "type": "tool_use",
                        "id": _wire_call_id(call_id),
                        "name": tools.wire_name(identity),
                        "input": arguments,
                    }
                ],
            )
            pending[call_id] = index
            seen_calls.add(call_id)
        elif kind == "tool_search_call":
            call_id, arguments = item.get("call_id"), item.get("arguments")
            if not isinstance(call_id, str) or not call_id or not isinstance(arguments, dict):
                raise invalid("Tool search calls require a call_id and object arguments")
            if call_id in seen_calls:
                raise invalid("Duplicate tool call_id")
            # Search history from a request without the search tool still names the client's search.
            identity = tools.identity(ToolIdentity("tool_search", None, False, search=True))
            if identity.arguments is not None:
                arguments = identity.arguments.encode(arguments)
            append(
                "assistant",
                [
                    {
                        "type": "tool_use",
                        "id": _wire_call_id(call_id),
                        "name": tools.wire_name(identity),
                        "input": arguments,
                    }
                ],
            )
            pending[call_id] = index
            seen_calls.add(call_id)
        elif kind in ("function_call_output", "custom_tool_call_output", "tool_search_output"):
            if kind != "tool_search_output" and is_external_task_input(item):
                if pending:
                    raise _tool_output_error(
                        "interrupted_tool_cycle", index=index, kind=str(kind), item=item, pending_count=len(pending)
                    )
                append("user", _content(item["output"]))
                continue
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise _tool_output_error(
                    "invalid_call_id", index=index, kind=str(kind), item=item, pending_count=len(pending)
                )
            reason = None
            if call_id in seen_calls and call_id not in pending:
                if kind == "custom_tool_call_output" and call_id in exec_results and not pending:
                    notify(call_id, _content(item.get("output")))
                    continue
                reason = "duplicate_result"
            elif call_id in call_ids and call_id not in seen_calls:
                reason = "out_of_order_result"
            elif call_id not in call_ids and pending:
                reason = "interrupted_tool_cycle"
            if reason is not None:
                raise _tool_output_error(reason, index=index, kind=str(kind), item=item, pending_count=len(pending))
            in_result = call_id in pending
            content = (
                _tool_references(tools, search_results[index], in_result=in_result)
                if kind == "tool_search_output"
                else _content(item.get("output"))
            )
            if in_result:
                result: dict[str, JsonValue] = {
                    "type": "tool_result",
                    "tool_use_id": _wire_call_id(call_id),
                    # An output without visible content is an empty string, never an empty text block.
                    "content": content or "",
                }
                results.append(result)
                if call_id in exec_calls:
                    exec_results[call_id] = result
                del pending[call_id]
                if not pending:
                    append("user", [*results, *held])
                    results.clear()
                    held.clear()
            else:
                # Codex delegation/imported history can contain output without
                # a call in this conversation. It is context, not a tool cycle.
                append(
                    "user",
                    [{"type": "text", "text": f"[Standalone {kind}: call_id={call_id}]"}, *content],
                )
        elif kind == "web_search_call":
            item_id = item.get("id")
            if not isinstance(item_id, str) or item_id in search_items:
                raise invalid("Invalid Claude search history")
            search_items.add(item_id)
        elif kind == "reasoning":
            encrypted = item.get("encrypted_content")
            if encrypted:
                if not isinstance(encrypted, str) or restore_reasoning is None:
                    raise invalid("Claude signed reasoning must be restored by its account-bound continuation")
                restored = restore_reasoning(encrypted)
                if restored.get("type") == "web_search":
                    item_id, blocks = search_replay(restored)
                    call = blocks[0]
                    assert isinstance(call, dict)
                    call_id = call["id"]
                    assert isinstance(call_id, str)
                    resumed = deferred.get(call_id)
                    if resumed is not None and not deferred_search(blocks):
                        # The result opened the response after the one that deferred the call.
                        if resumed.item_id != item_id:
                            raise invalid("Claude search state has no matching search item")
                        del deferred[call_id]
                        append("assistant", blocks[1:])
                        continue
                    if item_id not in search_items or call_id in deferred:
                        raise invalid("Claude search state has no matching search item")
                    search_items.remove(item_id)
                    if deferred_search(blocks):
                        # Anthropic keeps tool_use blocks last; the deferred call precedes its turn's client calls.
                        last = messages[-1] if messages else None
                        if not isinstance(last, dict) or last.get("role") != "assistant":
                            raise invalid("Deferred Claude search state must follow its assistant turn")
                        content = last["content"]
                        assert isinstance(content, list)
                        position = next(
                            (
                                position
                                for position, block in enumerate(content)
                                if isinstance(block, dict) and block.get("type") == "tool_use"
                            ),
                            len(content),
                        )
                        content.insert(position, call)
                        deferred[call_id] = _DeferredSearch(item_id, call, last)
                    else:
                        append("assistant", blocks)
                else:
                    append("assistant", [restored])
                continue
            # Portable summaries are explicit text, not invented signed thinking.
            summary = item.get("summary", [])
            if not isinstance(summary, list):
                raise invalid("Invalid reasoning summary")
            for block in summary:
                if not isinstance(block, dict) or not isinstance(block.get("text"), str):
                    raise invalid("Invalid reasoning summary block")
                if cast(str, block["text"]).strip():
                    append("assistant", [{"type": "text", "text": block["text"]}])
        else:
            raise invalid(f"Unsupported Claude Responses item: {kind}")
    if search_items:
        raise invalid("Claude search history requires its account-bound opaque state; resend portable context")
    if pending:
        raise invalid("Claude tool calls require their outputs before continuing", open_call_param())
    if not messages:
        raise invalid("Claude requests require at least one message")
    if isinstance(messages[-1], dict) and messages[-1].get("role") == "assistant":
        # Responses can resume after partial assistant output without new user
        # input. Claude interprets that ending as prefill, not a continuation.
        # Preserve the entire turn; never invent results for pending tools.
        append("user", [{"type": "text", "text": "(continue)"}])
        logger.info("claude_continuation_projected request_id=%s reason=assistant_tail", get_request_id())
    place_system()
    declarations[top_level_end:top_level_end] = promoted
    declares_tools = bool(declarations) or any(inline_tools.values())
    search_declared = any(isinstance(t, dict) and t.get("type") == "web_search_20250305" for t in declarations)
    resumed = _resume_deferred_searches(messages, deferred, search_declared=search_declared)
    # An omitted budget is the model's own output maximum (CLIProxyAPI): a lower default
    # truncated long adaptive thinking with max_tokens before any visible output.
    limit = payload.get("max_output_tokens", max_output_tokens)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or limit > max_output_tokens:
        raise invalid("Requested output limit exceeds the Claude model capability", "max_output_tokens")
    body: dict[str, JsonValue] = {
        "model": payload.get("model"),
        "messages": messages,
        "max_tokens": limit,
        "stream": payload.get("stream", False),
    }
    if "stop_sequences" in payload:
        stops = payload["stop_sequences"]
        if not isinstance(stops, list) or not stops or any(not isinstance(stop, str) or not stop for stop in stops):
            raise invalid("Claude stop sequences must be a non-empty array of non-empty strings", "stop")
        body["stop_sequences"] = stops
    if system:
        body["system"] = system
    if declarations:
        body["tools"] = declarations
    choice = _tool_choice_directive(payload.get("tool_choice", "auto"))
    if choice in _TOOL_CHOICE_DIRECTIVES:
        if declares_tools:
            body["tool_choice"] = {"type": "any" if choice == "required" else choice}
    elif isinstance(choice, dict):
        if choice.get("type") in ("web_search", "web_search_preview"):
            raise invalid("Forced hosted search is not supported for Claude", "tool_choice")
        identity = next(
            (
                identity
                for identity in tools.by_wire.values()
                if identity.name == choice.get("name") and identity.namespace == choice.get("namespace")
            ),
            None,
        )
        if identity is None:
            raise invalid("Unknown tool choice", "tool_choice")
        body["tool_choice"] = {"type": "tool", "name": tools.wire_name(identity)}
    else:
        raise invalid("Unsupported tool choice", "tool_choice")
    if payload.get("parallel_tool_calls") is False and declares_tools and choice != "none":
        # Anthropic's none choice has no parallelism control.
        selected = body["tool_choice"]
        assert isinstance(selected, dict)
        selected["disable_parallel_tool_use"] = True
    requested_reasoning = payload.get("reasoning")
    requested_effort = requested_reasoning.get("effort") if isinstance(requested_reasoning, dict) else None
    if requested_effort == "none" and always_thinks(str(payload.get("model"))):
        # The model has no off switch; its lightest effort comes closest to the request.
        requested_effort = "low"
    thinking = False
    if isinstance(requested_reasoning, dict) and requested_effort not in (None, "none"):
        if not isinstance(requested_effort, str) or requested_effort not in EFFORT_LEVELS:
            raise invalid("Unsupported Claude reasoning effort", "reasoning")
        if reasoning is None:
            raise invalid("This Claude model does not support reasoning", "reasoning")
        effort = reasoning.effective_effort(requested_effort)
        if effort is None:
            raise invalid(f"This Claude model does not support {requested_effort} reasoning", "reasoning")
        display = requested_reasoning.get("display")
        if display not in (None, "summarized", "omitted"):
            raise invalid("Unsupported Claude thinking display", "reasoning")
        summary = requested_reasoning.get("summary")
        if summary not in REASONING_SUMMARIES:
            raise invalid("Unsupported reasoning summary", "reasoning.summary")
        model_name = str(payload.get("model"))
        if reasoning.mode == "adaptive":
            body["thinking"] = {"type": "adaptive"}
            if display is None and summary_display(model_name, summary) == "summarized":
                display = "summarized"
            if display == "summarized":
                body["thinking"]["display"] = "summarized"
            body["output_config"] = {"effort": effort}
        else:
            budget = {"low": 4096, "medium": 8192, "high": 16384, "max": 32000}[effort]
            if budget < 1024 or budget >= limit:
                raise invalid("Claude thinking budget must be below max_output_tokens", "max_output_tokens")
            if _unsigned_open_turn(messages):
                # Manual thinking requires the open turn to begin with signed
                # thinking, and one turn runs in one thinking mode. A tool loop
                # produced without it continues with thinking off; the next
                # user turn re-enables it.
                body["thinking"] = {"type": "disabled"}
                logger.info(
                    "claude_thinking_projection request_id=%s reason=unsigned_open_turn mode=disabled",
                    get_request_id(),
                )
            else:
                body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        thinking = body["thinking"] != {"type": "disabled"}
        if thinking and display is None and summary_display(model_name, summary) == "updates":
            # Progress updates answer the user between tool calls; the model default omits their text.
            body["thinking"]["display"] = "updates"
        # Models that reject forced tool use receive ``auto`` at dispatch, which thinking accepts.
        if (
            thinking
            and (choice == "required" or isinstance(choice, dict))
            and not rejects_forced_tool_choice(str(payload.get("model")))
        ):
            raise invalid("Claude thinking cannot be combined with a forced tool choice", "tool_choice")
    text = payload.get("text")
    if isinstance(text, dict):
        output_format = text.get("format")
        if isinstance(output_format, dict) and output_format.get("type") not in (None, "text"):
            if output_format.get("type") != "json_schema" or not isinstance(output_format.get("schema"), dict):
                raise invalid("Claude structured output requires a JSON schema", "text.format")
            config = body.setdefault("output_config", {})
            assert isinstance(config, dict)
            config["format"] = {"type": "json_schema", "schema": output_format["schema"]}
        verbosity = text.get("verbosity")
        if verbosity is not None:
            raise invalid(
                "Claude has no Responses verbosity control; specify verbosity in instructions", "text.verbosity"
            )
    # An explicit null means "unset"; forwarding it would send ``null`` upstream.
    sampling = {field: payload[field] for field in ("temperature", "top_p") if payload.get(field) is not None}
    if thinking:
        for field, value in sampling.items():
            if value != _THINKING_SAMPLING[field]:
                raise invalid(f"Claude thinking accepts only {field}={_THINKING_SAMPLING[field]}; omit {field}", field)
        if len(sampling) > 1:
            raise invalid("Claude thinking accepts temperature or top_p, not both; omit top_p", "top_p")
    body.update(sampling)
    return MessagesProjection(body, tools, search_declared, resumed)


def _resume_deferred_searches(
    messages: list[JsonValue], deferred: dict[str, _DeferredSearch], *, search_declared: bool
) -> dict[str, tuple[str, dict[str, JsonValue]]]:
    """Keep the deferred searches Anthropic can still run; omit the rest.

    Anthropic runs a deferred search when the request continues its turn with a user message of only
    tool_result blocks and still declares the search tool. Interrupted or continued turns can never run
    it, and a call without its result is rejected, so the unanswered call is omitted.
    """
    resumed: dict[str, tuple[str, dict[str, JsonValue]]] = {}
    omitted: Counter[str] = Counter()
    for call_id, search in deferred.items():
        tail = messages[next(index for index, message in enumerate(messages) if message is search.message) + 1 :]
        if not search_declared:
            reason = "search_undeclared"
        elif len(tail) != 1:
            reason = "later_history"
        elif not _tool_results_only(tail[0]):
            reason = "extra_content"
        else:
            resumed[call_id] = (search.item_id, search.call)
            continue
        content = search.message["content"]
        assert isinstance(content, list)
        content.remove(search.call)
        omitted[reason] += 1
    if omitted:
        logger.info(
            "claude_deferred_search_omitted request_id=%s reasons=%s",
            get_request_id(),
            ",".join(f"{reason}:{count}" for reason, count in sorted(omitted.items())),
        )
    return resumed


def _tool_results_only(message: JsonValue) -> bool:
    content = message.get("content") if isinstance(message, dict) and message.get("role") == "user" else None
    return isinstance(content, list) and all(
        isinstance(block, dict) and block.get("type") == "tool_result" for block in content
    )
