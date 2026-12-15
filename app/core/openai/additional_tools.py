"""Responses Lite tool bundles for upstreams that declare tools only in ``tools``.

With Responses Lite, Codex records every change of its tool catalog as an ``additional_tools`` input item and
keeps those items in history after a switch to a model without Responses Lite. Such an upstream receives the
bundled declarations merged into ``tools``, as CLIProxyAPI (``responsesToolSources``) and OmniRoute
(``collectResponsesTools``) do: top-level declarations as sent, then each bundle in history order, the first
declaration of a tool winning and same-named namespaces merging their members.

Responses Lite groups plain functions under the reserved ``functions`` namespace, which Codex treats as no
namespace (``ToolRouter::build_tool_call``). Its members merge as top-level tools, and calls recorded under it
are calls without a namespace, as in opencodex and OmniRoute.

An upstream that can declare tools in place (Claude's inline ``tool_addition``) instead receives the client tools a
bundle adds after the conversation started where the bundle appeared, as CLIProxyAPI does (4f105a7, issue #9039):
merging them into ``tools`` would change the start of the prompt and rewrite every cached turn.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_dict, is_json_list

ADDITIONAL_TOOLS = "additional_tools"
DEFAULT_FUNCTION_NAMESPACE = "functions"
_CALL_TYPES = frozenset({"function_call", "custom_tool_call"})
_CLIENT_TOOL_TYPES = frozenset({"function", "custom"})

type _ToolKey = tuple[str, str | None, str]


def client_tool_namespace(namespace: str | None) -> str | None:
    """The namespace of a client tool; the reserved ``functions`` namespace is none."""
    return None if namespace in (None, "", DEFAULT_FUNCTION_NAMESPACE) else namespace


def additional_tool_bundles(items: Sequence[JsonValue]) -> list[list[JsonValue]]:
    """The declarations of every ``additional_tools`` item, in history order."""
    return [bundle for _, bundle in _indexed_bundles(items)]


def _indexed_bundles(items: Sequence[JsonValue]) -> list[tuple[int, list[JsonValue]]]:
    bundles: list[tuple[int, list[JsonValue]]] = []
    for index, item in enumerate(items):
        if is_json_dict(item) and item.get("type") == ADDITIONAL_TOOLS:
            tools = item.get("tools")
            if not is_json_list(tools):
                raise ClientPayloadError("additional_tools requires a tools array", param=f"input[{index}].tools")
            bundles.append((index, tools))
    return bundles


def first_conversation_index(items: Sequence[JsonValue]) -> int:
    """The index of the first input item that is neither a tool bundle nor a system or developer message."""
    for index, item in enumerate(items):
        if is_json_dict(item) and (
            item.get("type") == ADDITIONAL_TOOLS
            or item.get("type", "message") == "message"
            and item.get("role") in ("system", "developer")
        ):
            continue
        return index
    return len(items)


def collect_responses_tools(tools: Sequence[JsonValue], bundles: list[list[JsonValue]]) -> list[JsonValue]:
    """Top-level declarations unchanged, followed by the bundled declarations they do not already make.

    Malformed declarations are kept for the projection to reject.
    """
    if not bundles:
        return list(tools)
    catalog = _Catalog(tools)
    for bundle in bundles:
        catalog.merge(bundle)
    return catalog.merged


def split_responses_tools(
    tools: Sequence[JsonValue], items: Sequence[JsonValue], *, inline_from: int
) -> tuple[list[JsonValue], dict[int, list[JsonValue]]]:
    """Top-level declarations, and the client tools each later bundle adds, by input index.

    Bundles before ``inline_from`` merge into the top-level declarations as in ``collect_responses_tools``.
    A bundle at or after it contributes the function, custom and namespaced tools that no earlier declaration
    makes; a namespace an earlier declaration opened is repeated with only its new members. Its hosted tools,
    which have no inline form, still merge into the top-level declarations.
    """
    catalog = _Catalog(tools)
    additions: dict[int, list[JsonValue]] = {}
    for index, bundle in _indexed_bundles(items):
        if index < inline_from:
            catalog.merge(bundle)
            continue
        added = catalog.additions(bundle)
        if added:
            additions[index] = added
    return catalog.merged, additions


class _Catalog:
    """Declarations made so far; the first declaration of a tool wins."""

    def __init__(self, tools: Sequence[JsonValue]) -> None:
        self.merged = list(tools)
        self._seen: set[_ToolKey | None] = set()
        self._namespaces: dict[str, int] = {}
        for position, tool in enumerate(self.merged):
            namespace = _namespace(tool)
            if namespace is None:
                self._seen.add(_key(tool, None))
                continue
            name, members = namespace
            self._namespaces.setdefault(name, position)
            self._seen.update(_key(member, name) for member in members)

    def _claimed(self, tool: JsonValue, namespace: str | None) -> bool:
        key = _key(tool, namespace)
        if key is not None and key in self._seen:
            return False
        self._seen.add(key)
        return True

    def merge(self, bundle: list[JsonValue]) -> None:
        """Merge a bundle into the declarations, same-named namespaces merging their members."""
        for tool in bundle:
            namespace = _namespace(tool)
            if namespace is None:
                if self._claimed(tool, None):
                    self.merged.append(tool)
                continue
            name, members = namespace
            if client_tool_namespace(name) is None:
                self.merged.extend(member for member in members if self._claimed(member, None))
                continue
            added = [member for member in members if self._claimed(member, name)]
            position = self._namespaces.get(name)
            if position is None:
                if added:
                    self._namespaces[name] = len(self.merged)
                    self.merged.append({**_dict(tool), "tools": added})
            elif added:
                existing = _dict(self.merged[position])
                self.merged[position] = {**existing, "tools": [*_list(existing["tools"]), *added]}

    def additions(self, bundle: list[JsonValue]) -> list[JsonValue]:
        """The client tools a bundle adds, declared on their own; its new hosted tools merge."""
        added: list[JsonValue] = []
        for tool in bundle:
            namespace = _namespace(tool)
            if namespace is None:
                if not self._claimed(tool, None):
                    continue
                if is_json_dict(tool) and tool.get("type") in _CLIENT_TOOL_TYPES:
                    added.append(tool)
                else:
                    self.merged.append(tool)
                continue
            name, members = namespace
            if client_tool_namespace(name) is None:
                added.extend(member for member in members if self._claimed(member, None))
                continue
            new_members = [member for member in members if self._claimed(member, name)]
            if new_members:
                added.append({**_dict(tool), "tools": new_members})
        return added


def merge_additional_tools(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A Responses request with its bundles merged into ``tools`` and calls named without the reserved namespace."""
    items = payload.get("input")
    if not is_json_list(items):
        return payload
    bundles = additional_tool_bundles(items)
    if not bundles and not any(_reserved_namespace_call(item) for item in items):
        return payload
    result = dict(payload)
    if bundles:
        tools = payload.get("tools", [])
        if not is_json_list(tools):
            raise ClientPayloadError("Tools must be an array", param="tools")
        result["tools"] = collect_responses_tools(tools, bundles)
    result["input"] = [
        {key: value for key, value in item.items() if key != "namespace"}
        if is_json_dict(item) and _reserved_namespace_call(item)
        else item
        for item in items
        if not (is_json_dict(item) and item.get("type") == ADDITIONAL_TOOLS)
    ]
    return result


def _reserved_namespace_call(item: JsonValue) -> bool:
    return (
        is_json_dict(item)
        and item.get("type") in _CALL_TYPES
        and "namespace" in item
        and item["namespace"] in ("", DEFAULT_FUNCTION_NAMESPACE)
    )


def _namespace(tool: JsonValue) -> tuple[str, list[JsonValue]] | None:
    if not is_json_dict(tool) or tool.get("type") != "namespace":
        return None
    name, members = tool.get("name"), tool.get("tools")
    if not isinstance(name, str) or not is_json_list(members):
        return None
    return name, members


def _key(tool: JsonValue, namespace: str | None) -> _ToolKey | None:
    """A named tool is identified by namespace and name; a nameless hosted tool by its type."""
    if not is_json_dict(tool):
        return None
    name, kind = tool.get("name"), tool.get("type")
    if isinstance(name, str) and name:
        return ("tool", client_tool_namespace(namespace), name)
    if isinstance(kind, str) and namespace is None:
        return ("hosted", None, kind)
    return None


def _dict(value: JsonValue) -> dict[str, JsonValue]:
    assert is_json_dict(value)
    return value


def _list(value: JsonValue) -> list[JsonValue]:
    assert is_json_list(value)
    return value
