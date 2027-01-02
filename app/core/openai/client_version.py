"""The Codex version a client states in its catalog query or WebSocket user agent."""

from __future__ import annotations

import re

_CLIENT_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def parse_client_version(client_version: str | None) -> tuple[int, int, int] | None:
    match = _CLIENT_VERSION_RE.match(client_version or "")
    return (int(match[1]), int(match[2]), int(match[3])) if match is not None else None
