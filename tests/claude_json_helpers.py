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
