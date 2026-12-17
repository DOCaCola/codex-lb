from __future__ import annotations

import logging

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
        (None, None),
        ("", None),
        ("0", None),
        ("-1", None),
        ("1.5", None),
        ("128MiB", None),
        ("\u0661\u0662\u0663", None),
        (str((1 << 30) + 1), None),
    ],
)
def test_parse_max_message_bytes(header_value: str | None, expected: int | None) -> None:
    assert parse_max_message_bytes(header_value) == expected


def test_announced_limit_applies_to_the_account_that_announced_it() -> None:
    limits = UpstreamWebSocketMessageLimits()

    limits.record_handshake("acct_a", "134217728")

    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == 134217728
    assert limits.response_create_max_bytes("acct_b", default=_DEFAULT) == _DEFAULT
    assert limits.response_create_max_bytes(None, default=_DEFAULT) == _DEFAULT


def test_announced_limit_below_the_default_is_followed() -> None:
    limits = UpstreamWebSocketMessageLimits()

    limits.record_handshake("acct_a", "1048576")

    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == 1048576


@pytest.mark.parametrize("header_value", [None, "invalid"])
def test_handshake_without_a_valid_limit_returns_the_account_to_the_default(header_value: str | None) -> None:
    limits = UpstreamWebSocketMessageLimits()
    limits.record_handshake("acct_a", "134217728")

    limits.record_handshake("acct_a", header_value)

    assert limits.announced_bytes("acct_a") is None
    assert limits.response_create_max_bytes("acct_a", default=_DEFAULT) == _DEFAULT


def test_announced_limit_expires_without_a_fresh_handshake() -> None:
    now = 1_000.0
    limits = UpstreamWebSocketMessageLimits(clock=lambda: now)
    limits.record_handshake("acct_a", "134217728")

    now += 24 * 60 * 60
    assert limits.announced_bytes("acct_a") == 134217728

    now += 1
    assert limits.announced_bytes("acct_a") is None

    limits.record_handshake("acct_a", "134217728")
    assert limits.announced_bytes("acct_a") == 134217728


def test_limit_is_logged_only_when_it_changes(caplog: pytest.LogCaptureFixture) -> None:
    limits = UpstreamWebSocketMessageLimits()

    with caplog.at_level(logging.INFO, logger="app.core.clients.upstream_websocket_limits"):
        limits.record_handshake("acct_a", "134217728")
        limits.record_handshake("acct_a", "134217728")
        limits.record_handshake("acct_a", None)
        limits.record_handshake("acct_a", None)

    assert [record.getMessage() for record in caplog.records] == [
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=134217728 previous=None",
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=None previous=134217728",
    ]


def test_clear_forgets_every_account() -> None:
    limits = UpstreamWebSocketMessageLimits()
    limits.record_handshake("acct_a", "134217728")

    limits.clear()

    assert limits.announced_bytes("acct_a") is None
