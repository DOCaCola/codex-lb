"""The entity tag of the Codex model catalog this proxy serves.

A Codex client keeps the ``ETag`` of its last ``/models`` download and compares it with the
``x-models-etag`` that each WebSocket turn announces; any difference downloads the whole
catalog again. Upstream announces the tag of its own catalog, which never matches ours, so
turns announce the tag of the catalog this client is served.

The tag is derived from the served bytes alone, so restarts and replicas agree on it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import anyio

from app.core.clock import REAL_CLOCK, Clock
from app.core.types import JsonValue

CATALOG_TAG_EVENT = "codex.response.metadata"
CATALOG_TAG_HEADER = "x-models-etag"
# How long a catalog change may take to reach a client that keeps sending turns.
CATALOG_TAG_TTL_SECONDS = 60.0

CatalogTagSource = Callable[[], Awaitable[str | None]]

_USER_AGENT_VERSION_RE = re.compile(r"^[^/]+/(\d+\.\d+\.\d+)")


@dataclass(frozen=True, slots=True)
class CatalogScope:
    """Everything about a caller that changes the catalog it is served."""

    api_key_id: str | None
    persistent_client: bool
    reads_instructions_template: bool


class CatalogTagCache:
    def __init__(self, *, clock: Clock = REAL_CLOCK) -> None:
        self._entries: dict[CatalogScope, tuple[float, str]] = {}
        self._lock = anyio.Lock()
        self._clock = clock

    def record(self, scope: CatalogScope, tag: str) -> None:
        self._entries[scope] = (self._clock.monotonic(), tag)

    async def get(self, scope: CatalogScope, build: Callable[[], Awaitable[bytes]]) -> str:
        tag = self._fresh(scope)
        if tag is not None:
            return tag
        async with self._lock:
            tag = self._fresh(scope)
            if tag is None:
                tag = catalog_tag(await build())
                self.record(scope, tag)
            return tag

    def clear(self) -> None:
        self._entries.clear()

    def _fresh(self, scope: CatalogScope) -> str | None:
        entry = self._entries.get(scope)
        if entry is None or self._clock.monotonic() - entry[0] >= CATALOG_TAG_TTL_SECONDS:
            return None
        return entry[1]


_catalog_tag_cache = CatalogTagCache()


def get_catalog_tag_cache() -> CatalogTagCache:
    return _catalog_tag_cache


def catalog_tag(body: bytes) -> str:
    # Weak: a reverse proxy that compresses the response rewrites strong tags (sub2api #9199).
    return f'W/"{hashlib.sha256(body).hexdigest()}"'


def client_has_catalog(if_none_match: str | None, tag: str) -> bool:
    """Whether ``If-None-Match`` names the catalog with this tag, by RFC 9110 weak comparison."""
    if if_none_match is None:
        return False
    held = [value.strip().removeprefix("W/") for value in if_none_match.split(",")]
    return held == ["*"] or tag.removeprefix("W/") in held


def user_agent_client_version(user_agent: str | None) -> str | None:
    """The Codex version of a WebSocket client, which sends no ``client_version`` query."""
    match = _USER_AGENT_VERSION_RE.match(user_agent or "")
    return match.group(1) if match is not None else None


async def announce_served_catalog(
    event_type: str | None,
    payload: Mapping[str, JsonValue] | None,
    source: CatalogTagSource | None,
) -> dict[str, JsonValue] | None:
    """The event with our catalog's tag in place of upstream's; ``None`` when it announces none.

    Without a tag of our own the header is dropped, and the client keeps its catalog until
    its own cache expires.
    """
    if event_type != CATALOG_TAG_EVENT or payload is None:
        return None
    headers = payload.get("headers")
    if not isinstance(headers, Mapping) or all(name.lower() != CATALOG_TAG_HEADER for name in headers):
        return None
    rewritten = {name: value for name, value in headers.items() if name.lower() != CATALOG_TAG_HEADER}
    tag = await source() if source is not None else None
    if tag is not None:
        rewritten[CATALOG_TAG_HEADER] = tag
    return {**payload, "headers": rewritten}
