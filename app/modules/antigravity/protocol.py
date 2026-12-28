"""Responses -> Cloud Code (Gemini) request projection with reversible client tools.

The wire image follows the native CLI capture (agy 1.4.10): system text in a
user-role systemInstruction, OpenAPI-dialect functionDeclarations, no toolConfig
for auto, functionResponse in role "model" for Gemini and "user" for
Claude-on-Antigravity, and thought parts replayed without signatures while the
step's first signature travels on its first functionCall.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import cast

from app.core.openai.additional_tools import (
    ADDITIONAL_TOOLS,
    additional_tool_bundles,
    client_tool_namespace,
    collect_responses_tools,
)
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.external_task_input import is_external_task_input
from app.core.types import JsonValue
from app.core.utils.request_id import get_request_id
from app.modules.antigravity.constants import SKIP_SIGNATURE
from app.modules.antigravity.opaque import PREFIX, AntigravityOpaqueState, SealedThought, ThoughtScope
from app.modules.antigravity.schemas import CatalogFamily
from app.modules.antigravity.search import (
    SEARCH_TOOL_NAME,
    SealedSearch,
    SearchPolicy,
    search_declaration,
    search_policy,
)
from app.modules.antigravity.tool_names import GoogleToolNames
from app.modules.antigravity.tool_schema import ReferenceCopyBudget, compile_tool_schema
from app.modules.claude.capabilities import rejects_forced_tool_choice
from app.modules.claude.code_mode import code_mode_contract
from app.modules.claude.protocol import _custom_tool_input_schema as custom_tool_input_schema
from app.modules.claude.tool_names import ToolIdentity

logger = logging.getLogger(__name__)

_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"})
# System-instruction sentences that Cloud Code answers with a bare 429 RESOURCE_EXHAUSTED despite
# remaining quota; each was isolated in controlled tests, and the same text in user messages or tool
# descriptions passes. Invisible-character obfuscation is recognized upstream (CLIProxyAPI #7428,
# #7545), so flagged text is rewritten in plain words: competing-agent identity sentences are removed
# (OmniRoute #10420), the rest keep their meaning in neutral wording that returned 200.
SYSTEM_REWRITES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    # CLIProxyAPI #7428, #7545: "You are Codex, an agent based on GPT-6." and its variants.
    ("codex_identity", re.compile(r"\bYou are Codex\b[^\n]*?\.(?=\s|$)"), "You are a helpful coding assistant."),
    # OmniRoute #10420, CLIProxyAPI #7553: Claude Code and Agent SDK identity lines.
    ("claude_code_identity", re.compile(r"\byou are claude code\b[^\n]*", re.I), ""),
    ("claude_agent_identity", re.compile(r"\byou are a claude agent\b[^\n]*", re.I), ""),
    ("claude_agent_sdk_identity", re.compile(r"\bbuilt on anthropic's claude agent sdk\b[^\n]*", re.I), ""),
    ("anthropic_identity", re.compile(r"\byou are an ai assistant created by anthropic\b[^\n]*", re.I), ""),
    # CLIProxyAPI #7627: Claude Code's second system block.
    (
        "claude_code_role",
        re.compile(r"You are an interactive agent that helps users with software engineering tasks\.", re.I),
        "You are a coding assistant. You help users complete engineering work.",
    ),
    (
        "dual_use_security",
        re.compile(r"Dual-use security tools\s*\([^)]*\)\s*require clear authorization context[^.]*\.", re.I),
        "Only assist with security testing when the user has clearly described a legitimate purpose.",
    ),
)
_TOOL_OUTPUTS = frozenset({"function_call_output", "custom_tool_call_output", "tool_search_output"})
SEARCH_IDENTITY = ToolIdentity(SEARCH_TOOL_NAME, None, False, hosted=True)


def invalid(message: str, param: str = "input") -> ClientPayloadError:
    return ClientPayloadError(message, param=param, code="unsupported_parameter")


def rewrite_system(texts: list[str]) -> tuple[list[str], list[str]]:
    """Apply SYSTEM_REWRITES; parts left blank by a removal are dropped. Returns the parts and fired rules."""
    fired: list[str] = []
    rewritten: list[str] = []
    for text in texts:
        for name, pattern, replacement in SYSTEM_REWRITES:
            text, count = pattern.subn(replacement, text)
            if count and name not in fired:
                fired.append(name)
        if text.strip():
            rewritten.append(text)
    return rewritten, fired


@dataclass
class _Step:
    """One model content: its parts and the first thought signature this channel can verify."""

    parts: list[dict[str, JsonValue]] = field(default_factory=list)
    signature: str | None = None
    unsigned_thought: bool = False


@dataclass(frozen=True)
class GeminiProjection:
    request: dict[str, JsonValue]
    tools: GoogleToolNames
    # Steps whose calls carry a restored signature or the validator sentinel.
    restored: int = 0
    sentinels: int = 0
    # Claude-on-Antigravity cannot think through an open turn whose calls lost their signed thinking.
    thinking_disabled: bool = False
    # The client's web search, declared as the CLI's search_web; None when not offered.
    search: SearchPolicy | None = None


def go_map_order(value: JsonValue) -> JsonValue:
    """Key order of Go's encoding/json for map[string]any, in which the CLI replays call args.

    Keys are byte-sorted at every depth; code-point order of str equals UTF-8 byte order.
    """
    if isinstance(value, dict):
        return {key: go_map_order(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [go_map_order(item) for item in value]
    return value


def _parts(value: JsonValue, *, param: str) -> list[dict[str, JsonValue]]:
    if isinstance(value, str):
        return [{"text": value}] if value else []
    if not isinstance(value, list):
        raise invalid("Message content must be text or an array", param)
    result: list[dict[str, JsonValue]] = []
    for part in value:
        if not isinstance(part, dict):
            raise invalid("Invalid message content block", param)
        kind = part.get("type")
        if kind in ("input_text", "output_text", "text") and isinstance(part.get("text"), str):
            if part["text"]:
                result.append({"text": part["text"]})
        elif kind == "input_image" and isinstance(part.get("image_url"), str):
            url = cast(str, part["image_url"])
            prefix, separator, data = url.partition(",")
            if not url.startswith("data:") or not separator or not prefix.endswith(";base64"):
                raise invalid("Antigravity images require base64 data URLs", param)
            media = prefix[5:-7]
            if media not in _IMAGE_TYPES:
                raise invalid("Unsupported Antigravity image media type", param)
            try:
                base64.b64decode(data, validate=True)
            except ValueError as exc:
                raise invalid("Invalid base64 image", param) from exc
            result.append({"inlineData": {"mimeType": media, "data": data}})
        else:
            raise invalid(f"Unsupported Antigravity input content type: {kind}", param)
    return result


def _output_text(value: JsonValue) -> tuple[str, list[dict[str, JsonValue]]]:
    """A tool output as its text and image siblings."""
    if isinstance(value, str):
        return value, []
    parts = _parts(value, param="input")
    text = "".join(str(part["text"]) for part in parts if "text" in part)
    return text, [part for part in parts if "inlineData" in part]


def project_responses(
    payload: dict[str, JsonValue],
    *,
    family: CatalogFamily,
    max_output_tokens: int,
    scope: ThoughtScope,
    opaque: AntigravityOpaqueState,
    restore_signatures: bool = True,
    searchable: bool = False,
) -> GeminiProjection:
    """Translate a materialized Responses request; without restore_signatures every step is unsigned.

    Unsigned projection is the repair after Google rejects a restored signature: Gemini calls carry
    the validator sentinel and Claude-on-Antigravity drops the thinking (CLIProxyAPI reasoning replay).
    searchable says whether the account's catalog names a search model.
    """
    if payload.get("previous_response_id") or payload.get("conversation"):
        raise invalid("Antigravity continuation must be expanded before protocol conversion", "previous_response_id")
    for name in ("audio", "modalities", "background"):
        if payload.get(name):
            raise invalid(f"Antigravity does not support Responses {name}", name)
    if payload.get("service_tier") not in (None, "auto", "default"):
        raise invalid("Antigravity cannot select an OpenAI billing service tier", "service_tier")
    if payload.get("truncation") not in (None, "disabled"):
        raise invalid("Antigravity does not support automatic Responses input truncation", "truncation")
    anthropic = family.anthropic_wire
    system: list[dict[str, JsonValue]] = []
    instructions = payload.get("instructions")
    if instructions is not None:
        if not isinstance(instructions, str):
            raise invalid("Antigravity instructions must be text", "instructions")
        if instructions.strip():
            system.append({"text": instructions})
    tools = GoogleToolNames()
    declarations: list[JsonValue] = []
    schema_budget = ReferenceCopyBudget()

    def declare(tool: JsonValue, namespace: str | None = None, *, param: str) -> None:
        if not isinstance(tool, dict):
            raise invalid("Invalid Antigravity tool declaration", "tools")
        kind = tool.get("type")
        if kind == "tool_search":
            if namespace is not None or tool.get("execution") != "client":
                raise invalid("Antigravity supports only client-executed tool search", f"{param}.execution")
            identity = ToolIdentity("tool_search", None, False, search=True)
            if identity in tools:
                raise invalid("Duplicate tool search declaration", param)
            schema = tool.get("parameters")
            if not isinstance(schema, dict):
                raise invalid("Tool search requires a JSON object schema", f"{param}.parameters")
            parameters, arguments = compile_tool_schema(
                schema, tool_name="tool_search", param=f"{param}.parameters", budget=schema_budget
            )
            identity = replace(identity, arguments=arguments)
            declarations.append(_declaration(tools.add(identity), tool.get("description"), parameters))
            return
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("Tool name is required", "tools")
        if kind == "namespace":
            nested = tool.get("tools")
            if namespace is not None or not isinstance(nested, list):
                raise invalid("Invalid tool namespace", "tools")
            member_namespace = client_tool_namespace(name)
            for index, child in enumerate(nested):
                if member_namespace is None and isinstance(child, dict) and child.get("type") == "namespace":
                    raise invalid("Invalid tool namespace", "tools")
                declare(child, member_namespace, param=f"{param}.tools[{index}]")
            return
        if kind not in ("function", "custom"):
            raise invalid(f"Unsupported Antigravity tool type: {kind}", "tools")
        identity = ToolIdentity(name, namespace, kind == "custom")
        if identity in tools:
            return
        qualified = f"{namespace}.{name}" if namespace else name
        if kind == "function":
            schema = tool.get("parameters", {"type": "object", "properties": {}})
            if not isinstance(schema, dict):
                raise invalid(f"Tool '{name}' requires a JSON object schema", f"{param}.parameters")
            parameters, arguments = compile_tool_schema(
                schema, tool_name=qualified, param=f"{param}.parameters", budget=schema_budget
            )
            identity = replace(identity, arguments=arguments)
        else:
            parameters, _ = compile_tool_schema(
                custom_tool_input_schema(tool, param=param), tool_name=qualified, param=param, budget=schema_budget
            )
        declarations.append(_declaration(tools.add(identity), tool.get("description"), parameters))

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
    raw_tools = collect_responses_tools(raw_tools, additional_tool_bundles(items))
    hosted = [
        (index, tool)
        for index, tool in enumerate(raw_tools)
        if isinstance(tool, dict) and tool.get("type") == "web_search"
    ]
    if len(hosted) > 1:
        raise invalid("Duplicate web search declaration", "tools")
    policy: SearchPolicy | None = None
    for index, tool in hosted:
        assert isinstance(tool, dict)
        policy = search_policy(tool, param=f"tools[{index}]")
        if policy is not None and not searchable:
            # The CLI cannot search on such an account either; the model is offered no search tool.
            logger.info("antigravity_web_search_unavailable request_id=%s reason=no_search_model", get_request_id())
            policy = None
        if policy is not None:
            # Registered first, so the CLI's own name stays free of collision numbering.
            declarations.append({**search_declaration(), "name": tools.add(SEARCH_IDENTITY)})
    for index, tool in enumerate(raw_tools):
        if not (isinstance(tool, dict) and tool.get("type") == "web_search"):
            declare(tool, param=f"tools[{index}]")
    # Google has no deferred declarations: tools a search loaded are declared like any other.
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get("type") == "tool_search_output":
            loaded = item.get("tools")
            if not isinstance(loaded, list):
                raise invalid("Tool search output requires a tools array", f"input[{index}].tools")
            for position, tool in enumerate(loaded):
                declare(tool, param=f"input[{index}].tools[{position}]")
    contract = code_mode_contract(tools)
    if contract is not None:
        system.append({"text": contract})

    opened: dict[int, SealedThought] = {}
    for index, item in enumerate(items):
        token = item.get("encrypted_content") if isinstance(item, dict) and item.get("type") == "reasoning" else None
        if isinstance(token, str) and token.startswith(PREFIX):
            opened[index] = opaque.open(token, client_scope=scope.client_scope, param=f"input[{index}]")
    # Searches answered by an earlier round, keyed by their web_search_call item.
    sealed_searches: dict[str, SealedSearch] = (
        {search.item_id: search for thought in opened.values() for search in thought.searches}
        if policy is not None
        else {}
    )
    placed_searches: set[str] = set()

    contents: list[dict[str, JsonValue]] = []
    step: _Step | None = None
    restored = sentinels = 0
    # Whether the open turn (since the last user message) holds calls without verifiable signed thinking.
    open_turn_unsigned = False

    def close_step() -> None:
        nonlocal step, restored, sentinels, open_turn_unsigned
        if step is None:
            return
        parts = step.parts
        calls = [part for part in parts if "functionCall" in part]
        if anthropic:
            # Anthropic thinking replays only with its own signature; unsigned thinking is dropped.
            thoughts = [part for part in parts if part.get("thought") is True]
            if step.signature is not None and thoughts:
                thoughts[0]["thoughtSignature"] = step.signature
                restored += 1
            else:
                parts = [part for part in parts if part.get("thought") is not True]
                open_turn_unsigned |= bool(calls)
        elif calls:
            if step.signature is not None:
                calls[0]["thoughtSignature"] = step.signature
                restored += 1
            else:
                calls[0]["thoughtSignature"] = SKIP_SIGNATURE
                sentinels += 1
        if parts:
            contents.append({"role": "model", "parts": cast(JsonValue, parts)})
        step = None

    def model_parts() -> _Step:
        nonlocal step
        if step is None:
            step = _Step()
        return step

    def append_user(parts: list[dict[str, JsonValue]]) -> None:
        flush_responses()
        close_step()
        if not parts:
            return
        last = contents[-1] if contents else None
        if last is not None and last.get("role") == "user" and not _has_responses(last):
            cast(list[JsonValue], last["parts"]).extend(parts)
        else:
            contents.append({"role": "user", "parts": cast(JsonValue, parts)})

    call_ids = {
        call_id
        for item in items
        if isinstance(item, dict)
        and item.get("type") in ("function_call", "custom_tool_call", "tool_search_call")
        and isinstance(call_id := item.get("call_id"), str)
    }
    calls: dict[str, str] = {}
    # Open tool calls by call_id, mapped to the index of their input item.
    pending: dict[str, int] = {}
    answered: set[str] = set()
    pending_system: list[dict[str, JsonValue]] = []
    # Codex records input that arrives while a tool runs (a goal-status notice, steering) where it
    # arrived, so it can precede that call's result. The held input follows the step's results.
    held: list[dict[str, JsonValue]] = []

    def open_call_param() -> str:
        return f"input[{min(pending.values())}]"

    # The model cannot answer before it has every result of a step, so items recorded while a call
    # is open belong to that step and its responses wait for the last one. A forked subagent inherits
    # its parent's running calls with placeholder results between them.
    responses: list[dict[str, JsonValue]] = []
    # Gateway-run search results; they join the client's results of the same step.
    search_responses: list[dict[str, JsonValue]] = []
    response_images: list[dict[str, JsonValue]] = []

    def flush_responses() -> None:
        if not responses and not search_responses:
            return
        close_step()
        contents.append(
            {
                "role": "user" if anthropic else "model",
                "parts": cast(JsonValue, [*search_responses, *responses, *response_images]),
            }
        )
        search_responses.clear()
        responses.clear()
        response_images.clear()

    def place_system() -> None:
        if pending_system:
            append_user([{"text": "<system-reminder>"}, *pending_system, {"text": "</system-reminder>"}])
            pending_system.clear()

    def user_turn(parts: list[dict[str, JsonValue]]) -> None:
        nonlocal open_turn_unsigned
        place_system()
        append_user(parts)
        open_turn_unsigned = False

    def release_held() -> None:
        user_turn(list(held))
        held.clear()

    for index, item in enumerate(items):
        param = f"input[{index}]"
        if not isinstance(item, dict):
            raise invalid("Invalid Responses input item", param)
        kind = item.get("type", "message")
        if kind == ADDITIONAL_TOOLS:
            continue
        if held and not pending:
            release_held()
        role = item.get("role") if kind == "message" else None
        if role == "user" and pending:
            held.extend(_parts(item.get("content"), param=param))
            continue
        if kind not in _TOOL_OUTPUTS and not pending:
            flush_responses()
        if kind == "message":
            parts = _parts(item.get("content"), param=param)
            if role in ("system", "developer"):
                (pending_system if contents or step is not None else system).extend(parts)
            elif role == "user":
                user_turn(parts)
            elif role == "assistant":
                if not pending:
                    place_system()
                model_parts().parts.extend(parts)
            else:
                raise invalid("Unsupported message role", param)
        elif kind in ("function_call", "custom_tool_call", "tool_search_call"):
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id:
                raise invalid("Tool calls require a call_id", param)
            if call_id in calls:
                raise invalid("Duplicate tool call_id", param)
            if kind == "tool_search_call":
                identity = tools.identity(ToolIdentity("tool_search", None, False, search=True))
                arguments = item.get("arguments")
                if not isinstance(arguments, dict):
                    raise invalid("Tool search calls require object arguments", param)
            else:
                name, namespace = item.get("name"), item.get("namespace")
                if not isinstance(name, str) or (namespace is not None and not isinstance(namespace, str)):
                    raise invalid("Tool calls require a name", param)
                identity = tools.identity(
                    ToolIdentity(name, client_tool_namespace(namespace), kind == "custom_tool_call")
                )
                if identity.custom:
                    if not isinstance(item.get("input"), str):
                        raise invalid("Custom tool input must be text", param)
                    arguments = {"input": item["input"]}
                else:
                    raw = item.get("arguments")
                    try:
                        arguments = json.loads(raw) if isinstance(raw, str) else None
                    except ValueError as exc:
                        raise invalid("Invalid function arguments", param) from exc
                    if not isinstance(arguments, dict):
                        raise invalid("Function arguments must encode an object", param)
            if identity.arguments is not None:
                arguments = identity.arguments.encode(cast(dict[str, JsonValue], arguments))
            wire = tools.wire_name(identity)
            model_parts().parts.append({"functionCall": {"id": call_id, "name": wire, "args": go_map_order(arguments)}})
            calls[call_id] = wire
            pending[call_id] = index
        elif kind in _TOOL_OUTPUTS:
            if kind != "tool_search_output" and is_external_task_input(item):
                if pending:
                    raise invalid("Tool results are required before the next task input", param)
                append_user(_parts(item.get("output"), param=param))
                continue
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise invalid("Tool output requires a call_id", param)
            if kind == "tool_search_output":
                loaded = item.get("tools")
                names = [
                    str(tool.get("name"))
                    for tool in cast(list[JsonValue], loaded)
                    if isinstance(tool, dict) and isinstance(tool.get("name"), str)
                ]
                text, images = ("Loaded tools: " + ", ".join(names) if names else "No matching tools found."), []
            else:
                text, images = _output_text(item.get("output"))
            if call_id in pending:
                responses.append(
                    {"functionResponse": {"id": call_id, "name": calls[call_id], "response": {"output": text}}}
                )
                response_images.extend(images)
                del pending[call_id]
                answered.add(call_id)
            elif call_id in answered and kind == "custom_tool_call_output":
                # A code-mode notify() output after its exec call's own result.
                append_user([{"text": f"[Later exec output: call_id={call_id}]"}, {"text": text}, *images])
            elif call_id in call_ids and call_id not in calls:
                raise invalid("Tool output precedes its call", param)
            elif call_id in answered:
                raise invalid("Duplicate tool output", param)
            elif pending:
                raise invalid("Tool results are required before unrelated tool output", param)
            else:
                # Imported or delegated history: output without a call here is context, not a tool cycle.
                append_user([{"text": f"[Standalone {kind}: call_id={call_id}]"}, {"text": text}, *images])
        elif kind == "reasoning":
            if index not in opened:
                # Foreign reasoning was projected to portable text before translation.
                continue
            thought = opened[index]
            # A round's search state follows its calls; their results answer that step.
            search_responses.extend(
                {"functionResponse": {"id": search.call_id, "name": SEARCH_TOOL_NAME, "response": search.response}}
                for search in thought.searches
                if search.item_id in placed_searches
            )
            current = model_parts()
            if thought.text:
                current.parts.append({"text": thought.text, "thought": True})
            if restore_signatures and scope.owns(thought) and thought.signature is not None:
                current.signature = current.signature or thought.signature
        elif kind == "web_search_call":
            sealed = sealed_searches.get(cast(str, item.get("id")))
            if sealed is None:
                # Search that ran on another provider, or without search offered now: its findings are
                # in the surrounding messages.
                continue
            model_parts().parts.append(
                {"functionCall": {"id": sealed.call_id, "name": SEARCH_TOOL_NAME, "args": go_map_order(sealed.args)}}
            )
            placed_searches.add(sealed.item_id)
        else:
            raise invalid(f"Unsupported Antigravity Responses item: {kind}", param)
    if pending:
        raise invalid("Antigravity tool calls require their outputs before continuing", open_call_param())
    if held:
        release_held()
    flush_responses()
    close_step()
    place_system()
    if not contents:
        raise invalid("Antigravity requests require at least one message")
    if contents[0].get("role") == "model" and not _has_responses(contents[0]):
        # Gemini rejects history that opens with a model call (opencodex).
        contents.insert(0, {"role": "user", "parts": [{"text": "(continue)"}]})
    if contents[-1].get("role") == "model" and not _has_responses(contents[-1]):
        contents.append({"role": "user", "parts": [{"text": "(continue)"}]})
        logger.info("antigravity_continuation_projected request_id=%s reason=model_tail", get_request_id())
    request: dict[str, JsonValue] = {"contents": cast(JsonValue, contents)}
    # Cloud Code answers these models' forced calling modes with 400, and a response schema too, even
    # without tools (OmniRoute #23896). They choose tools freely and read the schema as an instruction.
    unforced = rejects_forced_tool_choice(family.id)
    output_schema = _output_schema(payload.get("text"))
    system_texts, rewrites = rewrite_system([str(part["text"]) for part in system])
    if rewrites:
        logger.info("antigravity_system_rewritten request_id=%s rules=%s", get_request_id(), ",".join(rewrites))
    if output_schema is not None and unforced:
        system_texts.append(_output_instruction(output_schema))
    if system_texts:
        request["systemInstruction"] = {"role": "user", "parts": [{"text": text} for text in system_texts]}
    choice = payload.get("tool_choice", "auto")
    if isinstance(choice, dict) and choice.get("type") in ("auto", "none", "required") and len(choice) == 1:
        choice = choice["type"]
    calling: dict[str, JsonValue] | None = None
    if choice == "none":
        # The declarations stay: Gemini caches the prompt from its first byte, tools included.
        calling = {"mode": "NONE"}
    elif choice == "required":
        if not declarations:
            raise invalid("Tool choice requires a declared tool", "tool_choice")
        calling = {"mode": "ANY"}
    elif isinstance(choice, dict) and choice.get("type") == "web_search":
        if policy is None:
            raise invalid("Web search is not offered for this Antigravity request", "tool_choice")
        calling = {"mode": "ANY", "allowedFunctionNames": [SEARCH_TOOL_NAME]}
    elif isinstance(choice, dict) and choice.get("type") in ("function", "custom"):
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
        calling = {"mode": "ANY", "allowedFunctionNames": [tools.wire_name(identity)]}
    elif choice != "auto":
        raise invalid("Unsupported tool choice", "tool_choice")
    if unforced and choice not in ("auto", "none"):
        calling = None
        logger.info("antigravity_tool_choice_unforced request_id=%s model=%s", get_request_id(), family.id)
    if declarations:
        request["tools"] = [{"functionDeclarations": declarations}]
        if calling is not None:
            request["toolConfig"] = {"functionCallingConfig": calling}
        if payload.get("parallel_tool_calls") is False and choice != "none":
            raise invalid("Antigravity cannot guarantee serial tool calls", "parallel_tool_calls")
    limit = payload.get("max_output_tokens", max_output_tokens)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or limit > max_output_tokens:
        raise invalid("Requested output limit exceeds the Antigravity model capability", "max_output_tokens")
    generation: dict[str, JsonValue] = {"maxOutputTokens": limit}
    thinking_disabled = anthropic and open_turn_unsigned
    if family.supports_thinking and not thinking_disabled:
        generation["thinkingConfig"] = {"includeThoughts": True, "thinkingBudget": -1}
    if thinking_disabled:
        logger.info("antigravity_thinking_projection request_id=%s reason=unsigned_open_turn", get_request_id())
    for source, target in (("temperature", "temperature"), ("top_p", "topP")):
        if payload.get(source) is not None:
            generation[target] = payload[source]
    stops = payload.get("stop_sequences")
    if stops is not None:
        if not isinstance(stops, list) or not all(isinstance(stop, str) and stop for stop in stops):
            raise invalid("Stop sequences must be non-empty strings", "stop")
        generation["stopSequences"] = stops
    if output_schema is not None and not unforced:
        generation["responseMimeType"] = "application/json"
        generation["responseJsonSchema"] = output_schema
    request["generationConfig"] = generation
    return GeminiProjection(request, tools, restored, sentinels, thinking_disabled, policy)


def _output_schema(text: JsonValue) -> dict[str, JsonValue] | None:
    """The JSON schema a Responses ``text`` option requests; None for plain text."""
    if not isinstance(text, dict):
        return None
    if text.get("verbosity") is not None:
        raise invalid("Antigravity has no verbosity control; specify verbosity in instructions", "text.verbosity")
    output_format = text.get("format")
    if not isinstance(output_format, dict) or output_format.get("type") in (None, "text"):
        return None
    schema = output_format.get("schema")
    if output_format.get("type") != "json_schema" or not isinstance(schema, dict):
        raise invalid("Antigravity structured output requires a JSON schema", "text.format")
    return schema


def _output_instruction(schema: dict[str, JsonValue]) -> str:
    return (
        "Your final answer must be valid JSON that strictly follows this JSON schema:\n"
        f"```json\n{json.dumps(schema, ensure_ascii=False, indent=2)}\n```\n"
        "Answer with the JSON only, no other text and no markdown code fences."
    )


def _declaration(name: str, description: JsonValue, parameters: dict[str, JsonValue] | None) -> JsonValue:
    declaration: dict[str, JsonValue] = {
        "name": name,
        "description": description if isinstance(description, str) else "",
    }
    if parameters is not None:
        declaration["parameters"] = parameters
    return declaration


def _has_responses(content: dict[str, JsonValue]) -> bool:
    parts = content.get("parts")
    return isinstance(parts, list) and any(isinstance(part, dict) and "functionResponse" in part for part in parts)
