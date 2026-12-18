from __future__ import annotations

import logging
from collections.abc import Mapping

import pytest
from sqlalchemy.exc import OperationalError

from app.core.clients.upstream_websocket_limits import (
    UpstreamWebSocketMessageLimits,
    parse_max_message_bytes,
)


class _Store:
    """Stands in for the accounts table."""

    def __init__(self, retained: Mapping[str, int] | None = None) -> None:
        self.retained: dict[str, int] = dict(retained or {})
        self.saves: list[dict[str, int | None]] = []
        self.failing = False

    async def load(self) -> dict[str, int]:
        return dict(self.retained)

    async def save(self, limits: Mapping[str, int | None]) -> None:
        if self.failing:
            raise OperationalError("UPDATE accounts", {}, Exception("database is locked"))
        self.saves.append(dict(limits))
        for account_id, limit in limits.items():
            if limit is None:
                self.retained.pop(account_id, None)
            else:
                self.retained[account_id] = limit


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
async def test_no_recorded_limit_leaves_the_dial_decision_to_the_handshake() -> None:
    limits = UpstreamWebSocketMessageLimits()

    assert limits.response_create_max_bytes("acct_a") is None
    assert limits.response_create_max_bytes(None) is None


@pytest.mark.asyncio
async def test_account_without_a_limit_uses_the_one_another_account_recorded() -> None:
    limits = UpstreamWebSocketMessageLimits()

    await limits.record_handshake("acct_a", 134217728)

    assert limits.response_create_max_bytes("acct_a") == 134217728
    assert limits.response_create_max_bytes("acct_b") == 134217728
    assert limits.response_create_max_bytes(None) == 134217728
    assert limits.announced_bytes("acct_b") is None


@pytest.mark.asyncio
async def test_account_without_a_limit_uses_the_largest_recorded_one() -> None:
    limits = UpstreamWebSocketMessageLimits()

    await limits.record_handshake("acct_a", 134217728)
    await limits.record_handshake("acct_b", 268435456)
    await limits.record_handshake("acct_c", 1048576)

    assert limits.response_create_max_bytes("acct_d") == 268435456


@pytest.mark.asyncio
async def test_own_limit_outranks_a_larger_one_of_another_account() -> None:
    limits = UpstreamWebSocketMessageLimits()

    await limits.record_handshake("acct_b", 134217728)
    await limits.record_handshake("acct_a", 1048576)

    assert limits.response_create_max_bytes("acct_a") == 1048576


@pytest.mark.asyncio
async def test_handshake_without_a_limit_removes_the_recorded_one() -> None:
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_a", 134217728)
    await limits.record_handshake("acct_b", 1048576)

    await limits.record_handshake("acct_a", None)

    assert limits.announced_bytes("acct_a") is None
    assert limits.response_create_max_bytes("acct_a") == 1048576

    await limits.record_handshake("acct_b", None)

    assert limits.response_create_max_bytes("acct_a") is None


@pytest.mark.asyncio
async def test_limits_are_retained_across_a_restart() -> None:
    store = _Store()
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)
    await limits.record_handshake("acct_a", 134217728)
    await limits.record_handshake("acct_b", 1048576)
    await limits.record_handshake("acct_b", None)

    assert store.saves == [{"acct_a": 134217728}, {"acct_b": 1048576}, {"acct_b": None}]

    restarted = UpstreamWebSocketMessageLimits()
    await restarted.restore(store)

    assert restarted.announced_bytes("acct_a") == 134217728
    assert restarted.announced_bytes("acct_b") is None


@pytest.mark.asyncio
async def test_handshake_before_restore_outranks_the_retained_limit() -> None:
    store = _Store({"acct_a": 134217728, "acct_b": 134217728, "acct_c": 134217728})
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_c", 134217728)
    await limits.record_handshake("acct_a", 1048576)
    await limits.record_handshake("acct_c", None)

    await limits.restore(store)

    assert limits.announced_bytes("acct_a") == 1048576
    assert limits.announced_bytes("acct_b") == 134217728
    assert limits.announced_bytes("acct_c") is None
    assert store.retained == {"acct_a": 1048576, "acct_b": 134217728}


@pytest.mark.asyncio
async def test_refresh_follows_what_another_replica_retained() -> None:
    store = _Store({"acct_a": 134217728, "acct_b": 134217728})
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)

    # Another replica saw a new limit for one account, no limit for the
    # second, and a first limit for a third.
    store.retained = {"acct_a": 1048576, "acct_c": 134217728}
    await limits.refresh()

    assert limits.announced_bytes("acct_a") == 1048576
    assert limits.announced_bytes("acct_b") is None
    assert limits.announced_bytes("acct_c") == 134217728
    assert store.saves == []


@pytest.mark.asyncio
async def test_failed_write_is_retried_by_the_next_handshake(caplog: pytest.LogCaptureFixture) -> None:
    store = _Store({"acct_a": 134217728})
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)
    store.failing = True

    with caplog.at_level(logging.WARNING, logger="app.core.clients.upstream_websocket_limits"):
        await limits.record_handshake("acct_a", None)

    assert limits.announced_bytes("acct_a") is None
    assert store.retained == {"acct_a": 134217728}
    assert [record.getMessage() for record in caplog.records] == [
        "Failed to retain upstream websocket message limits account_ids=['acct_a']"
    ]

    # The same announcement again changes nothing in memory, and still
    # delivers the write that failed.
    store.failing = False
    await limits.record_handshake("acct_a", None)

    assert store.saves == [{"acct_a": None}]
    assert store.retained == {}

    await limits.record_handshake("acct_a", None)

    assert store.saves == [{"acct_a": None}]


@pytest.mark.asyncio
async def test_failed_write_is_retried_by_a_handshake_of_another_account() -> None:
    store = _Store()
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)
    store.failing = True
    await limits.record_handshake("acct_a", 134217728)
    store.failing = False

    await limits.record_handshake("acct_b", 1048576)

    assert store.retained == {"acct_a": 134217728, "acct_b": 1048576}


@pytest.mark.asyncio
async def test_refresh_keeps_a_limit_the_store_does_not_hold_yet() -> None:
    store = _Store({"acct_a": 134217728, "acct_b": 134217728})
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)
    store.failing = True
    await limits.record_handshake("acct_a", 1048576)
    await limits.record_handshake("acct_b", None)

    await limits.refresh()

    assert limits.announced_bytes("acct_a") == 1048576
    assert limits.announced_bytes("acct_b") is None

    store.failing = False
    await limits.refresh()

    assert store.retained == {"acct_a": 1048576}
    assert limits.announced_bytes("acct_a") == 1048576
    assert limits.announced_bytes("acct_b") is None


@pytest.mark.asyncio
async def test_failed_read_reaches_the_caller_and_keeps_the_limits() -> None:
    class _Unreadable(_Store):
        async def load(self) -> dict[str, int]:
            raise OperationalError("SELECT accounts", {}, Exception("connection refused"))

    store = _Unreadable()
    limits = UpstreamWebSocketMessageLimits()
    await limits.record_handshake("acct_a", 134217728)

    with pytest.raises(OperationalError):
        await limits.restore(store)

    assert limits.announced_bytes("acct_a") == 134217728


@pytest.mark.asyncio
async def test_limit_is_logged_and_written_only_when_it_changes(caplog: pytest.LogCaptureFixture) -> None:
    store = _Store()
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)

    with caplog.at_level(logging.INFO, logger="app.core.clients.upstream_websocket_limits"):
        await limits.record_handshake("acct_a", 134217728)
        await limits.record_handshake("acct_a", 134217728)
        await limits.record_handshake("acct_a", None)
        await limits.record_handshake("acct_a", None)

    assert [record.getMessage() for record in caplog.records] == [
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=134217728 previous=None",
        "upstream_websocket_message_limit account_id=acct_a max_message_bytes=None previous=134217728",
    ]
    assert store.saves == [{"acct_a": 134217728}, {"acct_a": None}]
    assert store.retained == {}


@pytest.mark.asyncio
async def test_clear_forgets_every_account_and_the_store() -> None:
    store = _Store()
    limits = UpstreamWebSocketMessageLimits()
    await limits.restore(store)
    await limits.record_handshake("acct_a", 134217728)

    limits.clear()
    await limits.record_handshake("acct_b", 1048576)

    assert limits.announced_bytes("acct_a") is None
    assert store.saves == [{"acct_a": 134217728}]
