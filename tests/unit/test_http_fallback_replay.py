from __future__ import annotations

import hashlib
import json
import os

import pytest

from app.core.clock import RealClock
from app.core.types import JsonValue
from app.modules.proxy.replay_store import HTTPFallbackReplayStore, ReplayScope, continuation_store


@pytest.mark.asyncio
async def test_replay_survives_restart_and_scopes_content(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path)
    scope = ReplayScope("key-a", "thread-a")
    input_items: list[JsonValue] = [{"role": "user", "content": "private question"}]
    output: list[JsonValue] = [{"id": "fc_1", "type": "function_call", "call_id": "call_1", "arguments": "{}"}]
    delta: list[JsonValue] = [{"type": "function_call_output", "call_id": "call_1", "output": "private result"}]
    await store.remember(scope, "resp_1", json.dumps({"model": "gpt-6-astra", "input": input_items}), output, "acct")
    restarted = HTTPFallbackReplayStore(tmp_path)
    retained = await restarted.load(scope, "resp_1")
    assert retained is not None
    scoped = await restarted.histories(scope)
    assert [(record.response_id, record.history) for record in scoped] == [("resp_1", retained)]
    assert await restarted.histories(ReplayScope("key-b", "thread-a")) == []
    assert await restarted.histories(ReplayScope("key-a", "thread-b")) == []
    assert retained.expand(delta) == [*input_items, *output, *delta]
    assert retained.expand([*input_items, *output, *delta]) == [*input_items, *output, *delta]
    assert retained.expand(input_items) == [*input_items, *output, *input_items]
    assert await restarted.load(ReplayScope("key-b", "thread-a"), "resp_1") is None
    assert await restarted.load(ReplayScope("key-a", "thread-b"), "resp_1") is None
    assert all(path.stat().st_mode & 0o077 == 0 for path in tmp_path.glob("*.replay"))


@pytest.mark.asyncio
@pytest.mark.parametrize("max_memory_bytes", [64 * 1024 * 1024, 16])
async def test_record_is_the_digest_of_its_compact_json_body(tmp_path, max_memory_bytes):
    store = HTTPFallbackReplayStore(tmp_path, max_memory_bytes=max_memory_bytes)
    scope = ReplayScope("key", "thread")
    input_items: list[JsonValue] = [{"role": "user", "content": "caf\u00e9 [,] {}"}, {"type": "x", "n": [1, [2]]}]
    output: list[JsonValue] = [{"id": "fc_1", "type": "function_call", "call_id": "call_1", "arguments": "{}"}]
    await store.remember(scope, "resp", json.dumps({"model": "m", "input": input_items}), output, "acct")

    body = json.dumps(
        {"account_id": "acct", "model": "m", "input": input_items, "output": output}, separators=(",", ":")
    ).encode()
    stored = next(tmp_path.glob("*.replay")).read_bytes()
    assert stored == hashlib.sha256(body).hexdigest().encode() + b"\n" + body
    # Only a record within the memory budget stays resident; either way it loads.
    assert bool(store._resident) == (max_memory_bytes > len(stored))
    retained = await store.load(scope, "resp")
    assert retained is not None
    assert (retained.input, retained.output, retained.encoded_bytes) == (input_items, output, len(stored))


@pytest.mark.asyncio
async def test_chat_replay_retains_projected_and_canonical_input_separately(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path)
    scope = ReplayScope("key-a", "chat-a")
    projected: list[JsonValue] = [{"role": "assistant", "content": [{"type": "output_text", "text": "prior"}]}]
    canonical: list[JsonValue] = [{"role": "user", "content": [{"type": "input_text", "text": "hello"}]}]
    await store.remember(
        scope,
        "chat_response",
        json.dumps({"model": "claude", "input": projected}),
        [{"type": "function_call", "call_id": "call_1", "name": "lookup", "arguments": "{}"}],
        "account-a",
        chat_input=canonical,
        chat_instructions="Be concise",
    )
    history = await HTTPFallbackReplayStore(tmp_path).load(scope, "chat_response")
    assert history is not None
    assert history.input == projected
    assert history.chat_input == canonical
    assert history.chat_instructions == "Be concise"


@pytest.mark.asyncio
async def test_replay_expires_without_extending_on_read(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path, ttl_seconds=3600)
    scope = ReplayScope(None, "thread")
    await store.remember(scope, "resp", '{"model":"m","input":[]}', [], "acct")
    path = next(tmp_path.glob("*.replay"))
    stamp = path.stat().st_mtime
    assert await store.load(scope, "resp") is not None
    assert len(await store.histories(scope)) == 1
    assert path.stat().st_mtime == stamp
    os.utime(path, (stamp - 3601, stamp - 3601))
    assert await store.load(scope, "resp") is None
    assert await store.histories(scope) == []
    assert not path.exists()


@pytest.mark.asyncio
async def test_continuation_history_outlasts_a_pause_of_hours_and_expires_after_a_day(tmp_path):
    now = [1000.0]

    class TestClock(RealClock):
        def time(self) -> float:
            return now[0]

    store = continuation_store(tmp_path, clock=TestClock())
    assert store.directory == tmp_path / "http-fallback-replay"
    scope = ReplayScope("key", "thread")
    await store.remember(scope, "resp", '{"model":"m","input":[]}', [], "acct")
    now[0] += 4 * 3600
    await store.sweep()
    # Another user of the directory prunes with the same retention.
    assert await continuation_store(tmp_path, clock=TestClock()).load(scope, "resp") is not None
    now[0] += 20 * 3600
    assert await store.load(scope, "resp") is None
    assert not list(store.directory.glob("*.replay"))


@pytest.mark.asyncio
async def test_a_continued_record_keeps_an_hour_and_its_successor_a_day(tmp_path):
    now = [1000.0]

    class TestClock(RealClock):
        def time(self) -> float:
            return now[0]

    store = continuation_store(tmp_path, clock=TestClock())
    scope = ReplayScope("key", "thread")
    await store.remember(scope, "first", '{"model":"m","input":[]}', [], "acct")
    now[0] += 2 * 3600
    await store.remember(scope, "second", '{"model":"m","input":[]}', [], "acct", supersedes="first")
    now[0] += 3599
    # A retry of the second turn still finds the history it continued from.
    assert await store.load(scope, "first") is not None
    now[0] += 2
    assert await store.load(scope, "first") is None
    now[0] += 22 * 3600
    assert await store.load(scope, "second") is not None
    now[0] += 3600
    assert await store.load(scope, "second") is None


@pytest.mark.asyncio
async def test_budgets_evict_a_superseded_record_before_an_older_live_one(tmp_path):
    now = [1000.0]

    class TestClock(RealClock):
        def time(self) -> float:
            return now[0]

    store = HTTPFallbackReplayStore(tmp_path, ttl_seconds=24 * 3600, max_entries=2, clock=TestClock())
    idle = ReplayScope("key", "idle-thread")
    busy = ReplayScope("key", "busy-thread")
    await store.remember(idle, "idle", '{"model":"m","input":[]}', [], "acct")
    for index in range(1, 5):
        now[0] += 60
        await store.remember(
            busy,
            f"busy_{index}",
            '{"model":"m","input":[]}',
            [],
            "acct",
            supersedes=f"busy_{index - 1}" if index > 1 else None,
        )
    assert await store.load(idle, "idle") is not None
    assert await store.load(busy, "busy_4") is not None
    assert await store.load(busy, "busy_3") is None


@pytest.mark.asyncio
async def test_replay_bounds_count_disk_and_entry_size(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path, max_entries=2, max_total_bytes=300, max_entry_bytes=200)
    scope = ReplayScope(None, "thread")
    for index in range(5):
        await store.remember(scope, f"resp_{index}", '{"model":"m","input":[]}', [], "acct")
    paths = list(tmp_path.glob("*.replay"))
    assert len(paths) == 2
    assert sum(path.stat().st_size for path in paths) <= 300
    assert await store.load(scope, "resp_0") is None
    assert await store.load(scope, "resp_4") is not None
    await store.remember(scope, "huge", json.dumps({"model": "m", "input": "x" * 200}), [], "acct")
    assert await store.load(scope, "huge") is None


@pytest.mark.asyncio
async def test_replay_corrupt_and_unwritable_storage_fail_closed(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path)
    scope = ReplayScope(None, "thread")
    await store.remember(scope, "resp", '{"model":"m","input":[]}', [], "acct")
    path = next(tmp_path.glob("*.replay"))
    path.write_text("corrupt")
    assert await store.load(scope, "resp") is None
    invalid_store = HTTPFallbackReplayStore(path / "cannot-create-directory")
    await invalid_store.remember(scope, "resp", '{"model":"m","input":[]}', [], "acct")
    assert await invalid_store.load(scope, "resp") is None


@pytest.mark.asyncio
async def test_unresolved_delta_never_seeds_cache(tmp_path):
    store = HTTPFallbackReplayStore(tmp_path)
    scope = ReplayScope(None, "thread")
    await store.remember(scope, "resp", '{"model":"m","input":[],"previous_response_id":"missing"}', [], "acct")
    assert await store.load(scope, "resp") is None


@pytest.mark.asyncio
async def test_replay_spills_beyond_ram_budget_and_sweeps_without_requests(tmp_path):
    now = [1000.0]

    class TestClock(RealClock):
        def time(self) -> float:
            return now[0]

    store = HTTPFallbackReplayStore(tmp_path, max_memory_bytes=200, clock=TestClock())
    scope = ReplayScope(None, "thread")
    await store.remember(scope, "small", '{"model":"m","input":[]}', [], "acct")
    await store.remember(scope, "large", json.dumps({"model": "m", "input": "image" * 500}), [], "acct")
    assert sum(len(body) for _, body in store._resident.values()) <= 200
    retained = await store.load(scope, "large")
    assert retained is not None
    assert retained.input == [{"role": "user", "content": "image" * 500}]
    now[0] += 3601
    await store.sweep()
    assert not list(tmp_path.glob("*.replay"))
    assert not store._resident


@pytest.mark.asyncio
async def test_replay_concurrent_publishers_keep_disk_budget(tmp_path):
    import asyncio

    stores = [HTTPFallbackReplayStore(tmp_path, max_entries=3, max_total_bytes=500) for _ in range(2)]
    scope = ReplayScope(None, "thread")
    await asyncio.gather(
        *[
            stores[index % 2].remember(scope, f"resp_{index}", '{"model":"m","input":[]}', [], "acct")
            for index in range(10)
        ]
    )
    paths = list(tmp_path.glob("*.replay"))
    assert len(paths) == 3
    assert sum(path.stat().st_size for path in paths) <= 500
    assert not list(tmp_path.glob("*.tmp"))
