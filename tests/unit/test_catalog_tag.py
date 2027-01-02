from __future__ import annotations

import pytest

from app.modules.proxy.catalog_tag import (
    CATALOG_TAG_TTL_SECONDS,
    CatalogScope,
    CatalogTagCache,
    announce_served_catalog,
    catalog_tag,
    client_has_catalog,
    user_agent_client_version,
)
from tests.simulation.virtual_time import VirtualClock

_EVENT = "codex.response.metadata"


async def _ours() -> str:
    return 'W/"ours"'


@pytest.mark.parametrize("name", ["x-models-etag", "X-Models-Etag"])
@pytest.mark.parametrize("value", ['"upstream"', ['"upstream"']], ids=["string", "list"])
async def test_upstream_tag_is_replaced_by_the_served_one(name, value) -> None:
    payload = {"type": _EVENT, "headers": {"x-other": "kept", name: value}, "sequence_number": 0}

    event = await announce_served_catalog(_EVENT, payload, _ours)

    assert event == {**payload, "headers": {"x-other": "kept", "x-models-etag": 'W/"ours"'}}
    assert payload["headers"] == {"x-other": "kept", name: value}


async def test_upstream_tag_is_dropped_without_a_served_one() -> None:
    async def unavailable() -> None:
        return None

    payload = {"type": _EVENT, "headers": {"x-models-etag": '"upstream"'}}
    for source in (None, unavailable):
        assert await announce_served_catalog(_EVENT, payload, source) == {"type": _EVENT, "headers": {}}


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("response.created", {"type": "response.created", "headers": {"x-models-etag": "x"}}),
        (_EVENT, {"type": _EVENT, "headers": {"x-other": "kept"}}),
        (_EVENT, {"type": _EVENT}),
        (None, None),
    ],
)
async def test_events_without_a_tag_stay_untouched(event_type, payload) -> None:
    assert await announce_served_catalog(event_type, payload, _ours) is None


async def test_tag_is_rebuilt_once_it_expires_and_follows_served_catalogs() -> None:
    clock = VirtualClock()
    cache = CatalogTagCache(clock=clock)
    scope = CatalogScope(api_key_id="key", persistent_client=True, reads_instructions_template=True)
    bodies = [b"first", b"second"]

    async def build() -> bytes:
        return bodies.pop(0)

    assert await cache.get(scope, build) == catalog_tag(b"first")
    clock.advance(CATALOG_TAG_TTL_SECONDS - 1)
    assert await cache.get(scope, build) == catalog_tag(b"first")
    clock.advance(1)
    assert await cache.get(scope, build) == catalog_tag(b"second")

    cache.record(scope, catalog_tag(b"served"))
    assert await cache.get(scope, build) == catalog_tag(b"served")
    assert bodies == []


@pytest.mark.parametrize(
    ("if_none_match", "held"),
    [
        ('W/"ours"', True),
        ('"ours"', True),
        ('W/"older", W/"ours"', True),
        ("*", True),
        ('W/"older"', False),
        (None, False),
    ],
)
def test_client_holds_the_catalog_its_tags_name(if_none_match, held) -> None:
    assert client_has_catalog(if_none_match, 'W/"ours"') is held


@pytest.mark.parametrize(
    ("user_agent", "version"),
    [
        ("Codex Desktop/0.179.0 (Mac OS 26.1.0; arm64) unknown", "0.179.0"),
        ("codex-tui/0.162.1-doca (Windows)", "0.162.1"),
        ("python-requests", None),
        (None, None),
    ],
)
def test_client_version_comes_from_the_user_agent(user_agent, version) -> None:
    assert user_agent_client_version(user_agent) == version
