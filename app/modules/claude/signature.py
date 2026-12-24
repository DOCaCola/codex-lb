"""Block kind recorded in a Claude thinking signature.

Under ``display: "summarized"`` Anthropic returns progress updates and reasoning summaries alike as
``thinking`` blocks. The signature still tells them apart: base64 protobuf, container (field 2),
channel block (field 1), block kind (field 8), either ``thinking`` or ``narration`` (CLIProxyAPI
internal/signature/claude_validation.go). Anthropic does not document it, so an unreadable kind is an
expected outcome and never fails the response.
"""

from __future__ import annotations

import base64
from typing import Literal

ThinkingKind = Literal["thinking", "narration"]

_CONTAINER_FIELD = 2
_CHANNEL_FIELD = 1
_KIND_FIELD = 8
_KINDS: dict[bytes, ThinkingKind] = {b"thinking": "thinking", b"narration": "narration"}
_FIXED_WIDTHS = {1: 8, 5: 4}


def thinking_kind(signature: str) -> ThinkingKind | None:
    """The kind of the block this signature signs, or ``None`` when it states none we know."""
    try:
        payload = base64.b64decode(signature + "=" * (-len(signature) % 4), validate=True)
        kind = _bytes_field(_bytes_field(_bytes_field(payload, _CONTAINER_FIELD), _CHANNEL_FIELD), _KIND_FIELD)
    except ValueError:
        return None
    return _KINDS.get(kind)


def _bytes_field(message: bytes, number: int) -> bytes:
    """The first length-delimited field with this number."""
    position = 0
    while position < len(message):
        tag, position = _varint(message, position)
        wire_type = tag & 7
        if wire_type == 0:
            _, position = _varint(message, position)
            continue
        if wire_type == 2:
            size, position = _varint(message, position)
        elif wire_type in _FIXED_WIDTHS:
            size = _FIXED_WIDTHS[wire_type]
        else:
            raise ValueError("Unsupported protobuf wire type")
        end = position + size
        if end > len(message):
            raise ValueError("Truncated protobuf field")
        if wire_type == 2 and tag >> 3 == number:
            return message[position:end]
        position = end
    raise ValueError("Missing protobuf field")


def _varint(message: bytes, position: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if position >= len(message):
            break
        byte = message[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, position
    raise ValueError("Invalid protobuf varint")
