"""JSON objects that keep the encoded text of their top-level members.

A body that is already serialized (an upstream ``response.create`` frame) can
be parsed once into an :class:`EncodedJsonObject`. When a rewritten copy of it
is serialized again, every top-level member whose value is still identical
reuses its original text, so only the members that actually changed are
encoded. For an image-heavy frame that skips re-encoding tens of megabytes of
history that no rewrite touched.

Arrays are decoded and encoded one element at a time. A single ``json``
call keeps the interpreter lock until it returns, about a tenth of a second
for a hundred megabytes, and that stalls the event loop even when the call
runs in a worker thread. Between elements the lock is released, so a large
body handled in a worker thread leaves the loop responsive.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.core.types import JsonValue

_DECODER = json.JSONDecoder()
_ENCODER = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"))
_WHITESPACE = re.compile(r"[ \t\n\r]*")


@dataclass(frozen=True, slots=True)
class EncodedJsonObject:
    """A parsed JSON object and the source text of each top-level member value."""

    values: dict[str, JsonValue]
    encoded: dict[str, str]


def decode_json_object(text: str) -> EncodedJsonObject:
    """Parse a JSON object in one pass, recording each member's encoded value.

    Accepts and rejects exactly what ``json.loads`` does for an object, raising
    ``json.JSONDecodeError`` otherwise. A repeated key keeps its last value, as
    ``json.loads`` does.
    """
    values, encoded = _decode_members(text, keep_text=True)
    return EncodedJsonObject(values=values, encoded=encoded)


def loads_json_object(text: str) -> dict[str, JsonValue]:
    """Parse a JSON object as ``json.loads`` does, one array element at a time."""
    return _decode_members(text, keep_text=False)[0]


def _decode_members(text: str, *, keep_text: bool) -> tuple[dict[str, JsonValue], dict[str, str]]:
    values: dict[str, JsonValue] = {}
    encoded: dict[str, str] = {}
    index = _skip_whitespace(text, 0)
    if text[index : index + 1] != "{":
        raise json.JSONDecodeError("Expecting JSON object", text, index)
    index = _skip_whitespace(text, index + 1)
    if text[index : index + 1] == "}":
        index += 1
    else:
        while True:
            if text[index : index + 1] != '"':
                raise json.JSONDecodeError("Expecting property name enclosed in double quotes", text, index)
            key, index = _DECODER.raw_decode(text, index)
            index = _skip_whitespace(text, index)
            if text[index : index + 1] != ":":
                raise json.JSONDecodeError("Expecting ':' delimiter", text, index)
            start = _skip_whitespace(text, index + 1)
            value, end = _decode_value(text, start)
            values[key] = value
            if keep_text:
                encoded[key] = text[start:end]
            index = _skip_whitespace(text, end)
            delimiter = text[index : index + 1]
            index += 1
            if delimiter == "}":
                break
            if delimiter != ",":
                raise json.JSONDecodeError("Expecting ',' delimiter", text, index - 1)
            index = _skip_whitespace(text, index)
    end = _skip_whitespace(text, index)
    if end != len(text):
        raise json.JSONDecodeError("Extra data", text, end)
    return values, encoded


def _decode_value(text: str, start: int) -> tuple[JsonValue, int]:
    """Decode the value at ``start``; an array is decoded element by element."""
    if text[start : start + 1] != "[":
        return _DECODER.raw_decode(text, start)
    items: list[JsonValue] = []
    index = _skip_whitespace(text, start + 1)
    if text[index : index + 1] == "]":
        return items, index + 1
    while True:
        item, index = _DECODER.raw_decode(text, index)
        items.append(item)
        index = _skip_whitespace(text, index)
        delimiter = text[index : index + 1]
        index += 1
        if delimiter == "]":
            return items, index
        if delimiter != ",":
            raise json.JSONDecodeError("Expecting ',' delimiter", text, index - 1)
        index = _skip_whitespace(text, index)


def _skip_whitespace(text: str, index: int) -> int:
    match = _WHITESPACE.match(text, index)
    # The pattern accepts the empty string, so it matches at every index.
    assert match is not None
    return match.end()


def encode_json_object(payload: Mapping[str, JsonValue], source: EncodedJsonObject | None = None) -> str:
    """Serialize ``payload`` compactly, reusing ``source`` text for unchanged members.

    A member reuses its source text only when its value is structurally
    identical to the parsed source value, with JSON types kept distinct
    (``true`` is not ``1``). Every other member is encoded as ``json.dumps``
    would encode it with ``ensure_ascii=True`` and compact separators.
    """
    if source is None:
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    # One flat join: a large reused member is copied once, into the result.
    parts: list[str] = ["{"]
    for key, value in payload.items():
        encoded = source.encoded.get(key)
        if encoded is None or not _json_identical(value, source.values[key]):
            encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        if len(parts) > 1:
            parts.append(",")
        parts.extend((json.dumps(key, ensure_ascii=True), ":", encoded))
    parts.append("}")
    return "".join(parts)


def encode_json_object_parts(payload: Mapping[str, JsonValue]) -> list[str]:
    """Return the pieces of ``payload`` as compact ASCII JSON, arrays split per element.

    Joined, the pieces are the text ``encode_json_object(payload)`` returns.
    """
    parts: list[str] = ["{"]
    for key, value in payload.items():
        if len(parts) > 1:
            parts.append(",")
        parts.extend((json.dumps(key, ensure_ascii=True), ":"))
        if isinstance(value, list):
            parts.append("[")
            for index, item in enumerate(value):
                if index:
                    parts.append(",")
                parts.append(_ENCODER.encode(item))
            parts.append("]")
        else:
            parts.append(_ENCODER.encode(value))
    parts.append("}")
    return parts


def encode_json_object_by_item(payload: Mapping[str, JsonValue]) -> str:
    """Return what ``encode_json_object(payload)`` returns, encoding arrays per element."""
    return "".join(encode_json_object_parts(payload))


def _json_identical(left: JsonValue, right: JsonValue) -> bool:
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        assert isinstance(right, dict)
        return left.keys() == right.keys() and all(_json_identical(item, right[key]) for key, item in left.items())
    if isinstance(left, list):
        assert isinstance(right, list)
        return len(left) == len(right) and all(map(_json_identical, left, right))
    return left == right
