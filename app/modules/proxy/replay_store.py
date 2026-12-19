"""Private, bounded retention for continuation and checkpoint materialization.

Port of OpenCodex's input-plus-output retention and identity-checked full resend
rules (state.ts at 9a27e86992d7a014e0aa92c046199b9fac148201). Small serialized
entries stay resident; large histories spill to disk. Atomic files also persist
resident entries for restart recovery. SQLite's process lock serializes file
publication across workers without depending on Unix-only flock.

Records are encoded, hashed, written and decoded one history item at a time.
The work runs in a worker thread, and a single ``json`` call over an
image-heavy history would hold the interpreter lock, and with it the event
loop, for its whole duration.

Continuation history is kept for a day. A stateless provider cannot recover a
turn whose history expired, so retention has to outlast the pauses between
turns of a working session. OpenCodex keeps its response state for the same
period (RESPONSE_TTL_MS).

Every turn stores the whole conversation so far, so the record a turn
continued from is superseded once the turn's own record exists. Only a retry
of that turn reads the older record again. It is left an hour to live, which
keeps a day of retention within the entry and byte budgets.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
from collections import OrderedDict
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import anyio

from app.core.clock import REAL_CLOCK, Clock
from app.core.types import JsonValue
from app.core.utils.encoded_json import encode_json_object_parts, loads_json_object

logger = logging.getLogger(__name__)

# A record file starts with the hex SHA-256 of its body and a newline.
_DIGEST_HEADER_BYTES = hashlib.sha256().digest_size * 2 + 1

CONTINUATION_RETENTION_SECONDS = 24 * 60 * 60
SUPERSEDED_RETENTION_SECONDS = 60 * 60


@dataclass(frozen=True)
class ReplayScope:
    api_key_id: str | None
    conversation_id: str


@dataclass(frozen=True)
class ApiKeyScope:
    """Content-addressed records shared by every conversation of one API key."""

    api_key_id: str


type StoreScope = ReplayScope | ApiKeyScope


def _scope_metadata(scope: StoreScope) -> dict[str, str | None]:
    if isinstance(scope, ApiKeyScope):
        return {"api_key_id": scope.api_key_id}
    return {"api_key_id": scope.api_key_id, "conversation_id": scope.conversation_id}


@dataclass(frozen=True)
class ReplayHistory:
    account_id: str
    model: str
    input: list[JsonValue]
    output: list[JsonValue]
    chat_input: list[JsonValue] | None = None
    chat_instructions: str | None = None
    # Size of the stored record, a measure of how heavy the history is to process.
    encoded_bytes: int = field(default=0, compare=False)

    def expand(self, delta: list[JsonValue]) -> list[JsonValue]:
        history = [*self.input, *self.output]
        # Content equality alone does not distinguish a repeated user message
        # from a full resend. Require an upstream-issued output identity too.
        if (
            any(
                isinstance(item, dict)
                and any(isinstance(value := item.get(key), str) and value.strip() for key in ("id", "call_id"))
                for item in self.output
            )
            and delta[: len(history)] == history
        ):
            return delta
        return [*history, *delta]


@dataclass(frozen=True)
class ScopedReplayHistory:
    response_id: str
    history: ReplayHistory


def _history_from_record(serialized: bytes, content: bytes) -> ReplayHistory | None:
    """Decode a digest-checked record body; ``None`` when its members have the wrong types."""
    body = loads_json_object(content.decode())
    account_id = body.get("account_id")
    model = body.get("model")
    input_items = body.get("input")
    output = body.get("output")
    chat_input = body.get("chat_input")
    chat_instructions = body.get("chat_instructions")
    if (
        not isinstance(account_id, str)
        or not isinstance(model, str)
        or not isinstance(input_items, list)
        or not isinstance(output, list)
        or not (chat_input is None or isinstance(chat_input, list))
        or not (chat_instructions is None or isinstance(chat_instructions, str))
    ):
        return None
    return ReplayHistory(account_id, model, input_items, output, chat_input, chat_instructions, len(serialized))


class HTTPFallbackReplayStore:
    def __init__(
        self,
        directory: Path,
        *,
        ttl_seconds: float = 3600,
        superseded_ttl_seconds: float = SUPERSEDED_RETENTION_SECONDS,
        max_entries: int = 1000,
        max_entry_bytes: int = 256 * 1024 * 1024,
        max_total_bytes: int = 1024 * 1024 * 1024,
        max_memory_bytes: int = 64 * 1024 * 1024,
        clock: Clock = REAL_CLOCK,
    ) -> None:
        self.directory = directory
        self.ttl_seconds = ttl_seconds
        self.superseded_ttl_seconds = superseded_ttl_seconds
        self.max_entries = max_entries
        self.max_entry_bytes = max_entry_bytes
        self.max_total_bytes = max_total_bytes
        self.max_memory_bytes = max_memory_bytes
        self._clock = clock
        self._resident: OrderedDict[Path, tuple[int, bytes]] = OrderedDict()
        self._limiter = anyio.CapacityLimiter(1)

    def _path(self, scope: StoreScope, response_id: str) -> Path:
        key = json.dumps([*_scope_metadata(scope).values(), response_id]).encode()
        return self.directory / (hashlib.sha256(key).hexdigest() + ".replay")

    @contextmanager
    def _locked(self) -> Generator[None]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = self.directory / "cache.lock"
        os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
        connection = sqlite3.connect(lock_path, timeout=5)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield
        finally:
            connection.close()

    def _retain(self, path: Path, stamp: int, body: bytes) -> None:
        self._resident.pop(path, None)
        if len(body) > self.max_memory_bytes:
            return
        self._resident[path] = (stamp, body)
        total = sum(len(value) for _, value in self._resident.values())
        while total > self.max_memory_bytes:
            _, (_, removed) = self._resident.popitem(last=False)
            total -= len(removed)

    def _supersede(self, path: Path) -> None:
        """Leave a superseded record ``superseded_ttl_seconds`` to live.

        A record's modification time is its retention clock. Moving it back
        also makes the record the first one evicted under the budgets.
        """
        stamp = self._clock.time() - (self.ttl_seconds - self.superseded_ttl_seconds)
        if path.exists() and path.stat().st_mtime > stamp:
            os.utime(path, (stamp, stamp))
            self._resident.pop(path, None)

    def _prune(self, *, incoming_bytes: int = 0) -> None:
        entries: list[tuple[float, Path, int]] = []
        cutoff = self._clock.time() - self.ttl_seconds
        for path in self.directory.iterdir():
            if path.suffix not in {".replay", ".tmp"}:
                continue
            stat = path.stat()
            # No writer can be active while we hold the lock: tmp files are
            # leftovers of interrupted publication, never live entries.
            if path.suffix == ".tmp" or stat.st_mtime <= cutoff:
                path.unlink()
                self._resident.pop(path, None)
            else:
                entries.append((stat.st_mtime, path, stat.st_size))
        entries.sort()
        live_paths = {path for _, path, _ in entries}
        for path in list(self._resident):
            if path not in live_paths:
                self._resident.pop(path)
        total = sum(size for _, _, size in entries) + incoming_bytes
        count = len(entries) + bool(incoming_bytes)
        for _, path, size in entries:
            if count <= self.max_entries and total <= self.max_total_bytes:
                break
            path.unlink()
            self._resident.pop(path, None)
            count -= 1
            total -= size
        for sidecar in self.directory.glob("*.scope"):
            if not sidecar.with_suffix(".replay").exists():
                sidecar.unlink()

    async def load(self, scope: StoreScope, response_id: str) -> ReplayHistory | None:
        try:
            return await anyio.to_thread.run_sync(self._load, scope, response_id, limiter=self._limiter)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            logger.warning("http_fallback_replay_unavailable")
            return None

    async def histories(self, scope: ReplayScope) -> list[ScopedReplayHistory]:
        """Return only this client's live records for identity-based Chat replay."""
        try:
            return await anyio.to_thread.run_sync(self._histories, scope, limiter=self._limiter)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            logger.warning("http_fallback_replay_unavailable")
            return []

    def _histories(self, scope: ReplayScope) -> list[ScopedReplayHistory]:
        if not self.directory.exists():
            return []
        with self._locked():
            self._prune()
            result: list[ScopedReplayHistory] = []
            for sidecar in self.directory.glob("*.scope"):
                metadata = json.loads(sidecar.read_bytes())
                if (
                    not isinstance(metadata, dict)
                    or metadata.get("api_key_id") != scope.api_key_id
                    or metadata.get("conversation_id") != scope.conversation_id
                    or not isinstance(metadata.get("response_id"), str)
                ):
                    continue
                path = self._path(scope, metadata["response_id"])
                if path != sidecar.with_suffix(".replay"):
                    continue
                serialized = path.read_bytes()
                digest, separator, content = serialized.partition(b"\n")
                if not separator or digest != hashlib.sha256(content).hexdigest().encode():
                    continue
                history = _history_from_record(serialized, content)
                if history is None:
                    continue
                result.append(ScopedReplayHistory(metadata["response_id"], history))
            return result

    def _load(self, scope: StoreScope, response_id: str) -> ReplayHistory | None:
        with self._locked():
            self._prune()
            path = self._path(scope, response_id)
            if not path.exists():
                self._resident.pop(path, None)
                return None
            if path.stat().st_size > self.max_entry_bytes:
                path.unlink()
                self._resident.pop(path, None)
                return None
            stamp = path.stat().st_mtime_ns
            resident = self._resident.get(path)
            serialized = resident[1] if resident is not None and resident[0] == stamp else path.read_bytes()
            digest, separator, content = serialized.partition(b"\n")
            if not separator or digest != hashlib.sha256(content).hexdigest().encode():
                self._resident.pop(path, None)
                raise ValueError("Replay digest mismatch")
            self._retain(path, stamp, serialized)
            history = _history_from_record(serialized, content)
            if history is None:
                raise ValueError("Invalid replay entry")
            return history

    async def remember(
        self,
        scope: StoreScope,
        response_id: str,
        request_text: str,
        output: list[JsonValue],
        account_id: str,
        original_input: JsonValue = None,
        chat_input: list[JsonValue] | None = None,
        chat_instructions: str | None = None,
        *,
        supersedes: str | None = None,
    ) -> None:
        """Retain a turn's history; ``supersedes`` names the response the turn continued from."""
        try:
            await anyio.to_thread.run_sync(
                self._remember,
                scope,
                response_id,
                request_text,
                output,
                account_id,
                original_input,
                chat_input,
                chat_instructions,
                supersedes,
                limiter=self._limiter,
            )
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            # A completed model response must still settle and reach the client.
            # The next turn uses the explicit cache-miss recovery path.
            logger.warning("http_fallback_replay_not_retained")

    def _remember(
        self,
        scope: StoreScope,
        response_id: str,
        request_text: str,
        output: list[JsonValue],
        account_id: str,
        original_input: JsonValue,
        chat_input: list[JsonValue] | None,
        chat_instructions: str | None,
        supersedes: str | None,
    ) -> None:
        request = loads_json_object(request_text)
        if request.get("previous_response_id"):
            return
        input_value = original_input if original_input is not None else request.get("input", [])
        if isinstance(input_value, str):
            input_value = [{"role": "user", "content": input_value}]
        record: dict[str, JsonValue] = {
            "account_id": account_id,
            "model": request["model"],
            "input": cast(list[JsonValue], input_value),
            "output": output,
        }
        if chat_input is not None:
            record["chat_input"] = chat_input
            record["chat_instructions"] = chat_instructions
        # The parts are ASCII, so their lengths are the record's size on disk.
        parts = encode_json_object_parts(record)
        size = _DIGEST_HEADER_BYTES + sum(map(len, parts))
        if size > min(self.max_entry_bytes, self.max_total_bytes):
            logger.warning("http_fallback_replay_entry_too_large bytes=%d", size)
            return
        resident = size <= self.max_memory_bytes
        with self._locked():
            path = self._path(scope, response_id)
            path.unlink(missing_ok=True)
            if supersedes is not None:
                # Before pruning, so the budgets evict it ahead of an older live record.
                self._supersede(self._path(scope, supersedes))
            self._prune(incoming_bytes=size)
            fd, name = tempfile.mkstemp(suffix=".tmp", dir=self.directory)
            temporary = Path(name)
            try:
                with os.fdopen(fd, "wb") as stream:
                    # The digest precedes the body it covers: reserve its place,
                    # hash while writing, then fill it in.
                    stream.write(bytes(_DIGEST_HEADER_BYTES))
                    digest = hashlib.sha256()
                    chunks: list[bytes] = []
                    for part in parts:
                        chunk = part.encode("ascii")
                        digest.update(chunk)
                        stream.write(chunk)
                        if resident:
                            chunks.append(chunk)
                    header = digest.hexdigest().encode() + b"\n"
                    stream.seek(0)
                    stream.write(header)
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(path)
                completed_at = self._clock.time()
                os.utime(path, (completed_at, completed_at))
                self._resident.pop(path, None)
                if resident:
                    self._retain(path, path.stat().st_mtime_ns, header + b"".join(chunks))
                sidecar = path.with_suffix(".scope")
                sidecar_fd, sidecar_name = tempfile.mkstemp(suffix=".tmp", dir=self.directory)
                sidecar_temporary = Path(sidecar_name)
                try:
                    with os.fdopen(sidecar_fd, "wb") as stream:
                        stream.write(
                            json.dumps(
                                {**_scope_metadata(scope), "response_id": response_id},
                                separators=(",", ":"),
                            ).encode()
                        )
                        stream.flush()
                        os.fsync(stream.fileno())
                    sidecar_temporary.replace(sidecar)
                finally:
                    sidecar_temporary.unlink(missing_ok=True)
            finally:
                temporary.unlink(missing_ok=True)

    async def sweep(self) -> None:
        try:
            await anyio.to_thread.run_sync(self._sweep, limiter=self._limiter)
        except (OSError, sqlite3.Error):
            logger.warning("http_fallback_replay_cleanup_failed")

    def _sweep(self) -> None:
        if self.directory.exists():
            with self._locked():
                self._prune()


def continuation_store(data_dir: Path, *, clock: Clock = REAL_CLOCK) -> HTTPFallbackReplayStore:
    """The continuation history shared by native HTTP fallback and stateless model sources.

    Each instance prunes the directory with its own retention, so every user of
    the directory is built here.
    """
    return HTTPFallbackReplayStore(
        data_dir / "http-fallback-replay", ttl_seconds=CONTINUATION_RETENTION_SECONDS, clock=clock
    )
