from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from app.core.clients.upstream_websocket_limits import (
    UpstreamWebSocketMessageLimits,
    parse_max_message_bytes,
)

_DEFAULT = 15 * 1024 * 1024


@pytest.mark.parametrize(
    ("header_value", "expected"),
    [
        ("134217728", 134217728),
        (" 1048576 ", 1048576),
        (str(1 << 30), 1 << 30),
        ("000134217728", 134217728),
        ("0" * 5000 + "1048576", 1048576),
        (None, None),
        ("", None),
        ("0", None),
        ("0" * 5000, None),
        ("-1", None),
        ("1.5", None),
        ("128MiB", None),
        ("\u0661\u0662\u0663", None),
        (str((1 << 30) + 1), None),
        ("9" * 5000, None),
    ],
)
def test_parse_max_message_bytes(header_value: str | None, expected: int | None) -> None:
    assert parse_max_message_bytes(header_value) == expected


@pytest.mark.asyncio
async def test_announced_limit_applies_to_the_account_that_announced_it() -> None:
    limits = UpstreamWebSocketMessageLimits()

    await limits.record_handshake("acct_a", 134217728)

    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == 134217728
    assert limits.response_create_max_bytes("acct_b", default=_DEFAULT) == _DEFAULT
    assert limits.response_create_max_bytes(None, default=_DEFAULT) == _DEFAULT


@pytest.mark.asyncio
async def test_announced_limit_below_the_default_is_followed() -> None:
    limits = UpstreamWebSocketMessageLimits()

    await limits.record_handshake("acct_a", 1048576)

    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == 1048576


@pytest.mark.asyncio
async def test_handshake_without_a_limit_returns_the_account_to_the_default() -> None:
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_a", 134217728)

    await limits.record_handshake("acct_a", None)

    assert limits.announced_bytes("acct_a") is None
    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == _DEFAULT


@pytest.mark.asyncio
async def test_limits_are_retained_across_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "upstream-websocket-limits.json"
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(path)
    await limits.record_handshake("acct_a", 134217728)
    await limits.record_handshake("acct_b", 1048576)
    await limits.record_handshake("acct_b", None)

    assert json.loads(path.read_text()) == {"acct_a": 134217728}

    restarted = UpstreamWebSocketMessageLimits()
    await restarted.restore(path)

    assert restarted.announced_bytes("acct_a") == 134217728
    assert restarted.announced_bytes("acct_b") is None


@pytest.mark.asyncio
async def test_handshake_before_restore_outranks_the_retained_limit(tmp_path: Path) -> None:
    path = tmp_path / "upstream-websocket-limits.json"
    path.write_text(json.dumps({"acct_a": 134217728, "acct_b": 134217728}))
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_a", 1048576)

    await limits.restore(path)

    assert limits.announced_bytes("acct_a") == 1048576
    assert limits.announced_bytes("acct_b") == 134217728


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    ["", "not json", "[]", json.dumps({"acct_a": "134217728", "acct_b": 0, "acct_c": True, "acct_d": 1 << 31})],
)
async def test_unusable_retained_limits_are_ignored(tmp_path: Path, content: str) -> None:
    path = tmp_path / "upstream-websocket-limits.json"
    path.write_text(content)
    limits = UpstreamWebSocketMessageLimits()

    await limits.restore(path)

    for account_id in ("acct_a", "acct_b", "acct_c", "acct_d"):
        assert limits.announced_bytes(account_id) is None


@pytest.mark.asyncio
async def test_limit_is_logged_and_written_only_when_it_changes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "upstream-websocket-limits.json"
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(path)

    with caplog.at_level(logging.INFO, logger="app.core.clients.upstream_websocket_limits"):
        await limits.record_handshake("acct_a", 134217728)
        written = path.stat().st_ino
        await limits.record_handshake("acct_a", 134217728)
        assert path.stat().st_ino == written
        await limits.record_handshake("acct_a", None)
        await limits.record_handshake("acct_a", None)

    assert [record.getMessage() for record in caplog.records] == [
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=134217728 previous=None",
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=None previous=134217728",
    ]
    assert json.loads(path.read_text()) == {}


@pytest.mark.asyncio
async def test_clear_forgets_every_account() -> None:
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_a", 134217728)

    limits.clear()

    assert limits.announced_bytes("acct_a") is None
