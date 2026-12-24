import base64
import gzip
import json
from collections.abc import Mapping

from pydantic import JsonValue


def array(value: JsonValue) -> list[JsonValue]:
    assert isinstance(value, list)
    return value


def at(value: JsonValue, *path: str | int) -> JsonValue:
    for key in path:
        if isinstance(key, str):
            assert isinstance(value, dict)
            value = value[key]
        else:
            assert isinstance(value, list)
            value = value[key]
    return value


def wire_json(data: bytes, headers: Mapping[str, str]) -> JsonValue:
    """The JSON a Claude upstream request carried, decoding its gzip content encoding."""
    return json.loads(gzip.decompress(data) if headers.get("content-encoding") == "gzip" else data)


def posted_json(kwargs: Mapping[str, object]) -> JsonValue:
    data, headers = kwargs["data"], kwargs["headers"]
    assert isinstance(data, bytes) and isinstance(headers, Mapping)
    return wire_json(data, headers)


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*encoded, value])


def protobuf_field(number: int, value: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(value)) + value


def claude_signature(kind: str) -> str:
    """A synthetic thinking signature with the field layout of Anthropic's version 4 envelope."""
    channel = b"\x08\x10" + protobuf_field(6, b"claude-opus-5-5") + protobuf_field(8, kind.encode())
    container = protobuf_field(1, channel) + protobuf_field(5, b"s" * 200)
    return base64.b64encode(b"\x08\x04" + protobuf_field(2, container)).decode()
