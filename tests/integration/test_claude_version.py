import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.db.models import ClaudeClientBuild, ClaudeVersionState
from app.db.session import SessionLocal
from app.modules.claude import version
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.profile import ClientBuild
from app.modules.claude.version import (
    BASELINE_VERSION,
    REVIEWED_BUILDS,
    ClaudeVersionService,
    PackageDist,
    RejectedRelease,
)

pytestmark = pytest.mark.integration

DIST = PackageDist(
    tarball="https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-2.1.360.tgz",
    integrity="sha512-" + "A" * 86 + "==",
)


def feed(monkeypatch, *, status=200, tag="v2.1.360", prerelease=False):
    calls = []

    @asynccontextmanager
    async def get(url, **kwargs):
        calls.append((url, kwargs))
        yield SimpleNamespace(status=status, headers={"ETag": '"release"'})

    @asynccontextmanager
    async def lease():
        yield SimpleNamespace(get=get)

    monkeypatch.setattr(version, "lease_model_source_session", lease)
    monkeypatch.setattr(
        version,
        "bounded_body",
        AsyncMock(return_value=json.dumps({"tag_name": tag, "draft": False, "prerelease": prerelease}).encode()),
    )
    return calls


def build_check(monkeypatch, result: str | Exception = "v26.13.0"):
    package = AsyncMock(return_value=DIST)
    identity = AsyncMock(side_effect=[result] if not isinstance(result, Exception) else result)
    monkeypatch.setattr(version, "_package_dist", package)
    monkeypatch.setattr(version, "_verified_runtime_version", identity)
    return package, identity


async def test_new_release_is_adopted_only_as_a_verified_build(async_client, monkeypatch):
    calls = feed(monkeypatch)
    package, identity = build_check(monkeypatch)
    now = datetime(2026, 11, 1)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        assert await service.snapshot() == REVIEWED_BUILDS[BASELINE_VERSION]
        await service.refresh(now=now)
        assert await service.snapshot() == ClientBuild("2.1.360", "0.128.0", "v26.13.0")
        package.assert_awaited_once_with("2.1.360")
        identity.assert_awaited_once_with(DIST, sdk_version="0.128.0")
        stored = await session.get(ClaudeClientBuild, "2.1.360")
        assert stored is not None and stored.integrity == DIST.integrity
        await service.refresh(now=now + timedelta(hours=23))
        assert len(calls) == 1
        assert await service.pin("2.1.282") == REVIEWED_BUILDS["2.1.282"]
    calls = feed(monkeypatch, status=304)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now + timedelta(days=1))
        state = await service.status()
        assert state.effective.version == "2.1.282"
        assert state.last_checked_at == now + timedelta(days=1)
        assert state.last_changed_at == now
        assert calls[0][1]["headers"]["If-None-Match"] == '"release"'
        assert [build.version for build in state.builds] == ["2.1.360", "2.1.355", "2.1.316", "2.1.282"]
        await service.pin(None)
        assert (await service.snapshot()).version == "2.1.360"
        assert identity.await_count == 1


async def test_reviewed_release_needs_no_download(async_client, monkeypatch):
    feed(monkeypatch, tag="v" + BASELINE_VERSION)
    package, _ = build_check(monkeypatch)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=datetime(2026, 11, 1))
        assert (await service.status()).last_checked_at == datetime(2026, 11, 1)
    package.assert_not_awaited()


async def test_rejected_release_is_never_downloaded_again(async_client, monkeypatch):
    feed(monkeypatch)
    _, identity = build_check(monkeypatch, RejectedRelease("Claude Code binary has no unambiguous runtime version"))
    now = datetime(2026, 11, 1)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now)
        # The same release, answered in full or as unchanged, stays rejected.
        for day, status in ((0, 200), (1, 200), (2, 304)):
            calls = feed(monkeypatch, status=status)
            await service.refresh(now=now + timedelta(days=day))
            state = await service.status()
            assert len(calls) == (1 if day else 0)
            assert state.effective.version == BASELINE_VERSION
            assert state.error is not None and state.error.startswith("Claude Code 2.1.360 needs review:")
            assert state.retry_at is None
            assert state.last_checked_at == now + timedelta(days=day)
        assert identity.await_count == 1
        # Only another release is downloaded.
        feed(monkeypatch, tag="v2.1.361")
        build_check(monkeypatch)
        await service.refresh(now=now + timedelta(days=3))
        state = await service.status()
        assert state.effective.version == "2.1.361"
        assert state.error is None
        row = await session.get(ClaudeVersionState, 1)
        assert row is not None and row.rejected_version is None


async def test_reviewing_a_rejected_release_adopts_it(async_client, monkeypatch):
    feed(monkeypatch)
    build_check(monkeypatch, RejectedRelease("Claude Code binary does not contain the verified SDK version 0.128.0"))
    now = datetime(2026, 11, 1)
    reviewed = ClientBuild("2.1.360", "0.130.0", "v26.13.0")
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now)
        monkeypatch.setitem(REVIEWED_BUILDS, "2.1.360", reviewed)
        monkeypatch.setattr(version, "BASELINE_VERSION", "2.1.360")
        assert await service.snapshot() == reviewed
        feed(monkeypatch, status=304)
        await service.refresh(now=now + timedelta(days=1))
        assert (await service.status()).error is None


@pytest.mark.parametrize("failure", [TimeoutError(), ClaudeError("Claude Code package returned HTTP 503")])
async def test_failed_download_is_repeated_only_at_the_next_daily_check(async_client, monkeypatch, failure):
    feed(monkeypatch)
    _, identity = build_check(monkeypatch, failure)
    now = datetime(2026, 11, 1)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now)
        await service.refresh(now=now + timedelta(hours=23))
        state = await service.status()
        assert identity.await_count == 1
        assert state.effective.version == BASELINE_VERSION
        assert state.error is not None
        assert state.retry_at == now + version.CHECK_INTERVAL
        assert state.last_checked_at is None
        row = await session.get(ClaudeVersionState, 1)
        assert row is not None and row.etag is None and row.rejected_version is None
    calls = feed(monkeypatch)
    build_check(monkeypatch)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now + version.CHECK_INTERVAL)
        assert (await service.snapshot()).version == "2.1.360"
    assert "If-None-Match" not in calls[0][1]["headers"]


async def test_failed_package_metadata_is_retried_soon(async_client, monkeypatch):
    feed(monkeypatch)
    package, identity = build_check(monkeypatch)
    package.side_effect = ClaudeError("Claude Code package metadata returned HTTP 503")
    now = datetime(2026, 11, 1)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now)
        assert (await service.status()).retry_at == now + version.RETRY_INTERVAL
    identity.assert_not_awaited()


async def test_newer_reviewed_baseline_outranks_an_older_discovered_release(async_client):
    async with SessionLocal() as session:
        session.add(ClaudeVersionState(id=1, discovered_version="2.1.316"))
        await session.commit()
        service = ClaudeVersionService(session)
        assert (await service.snapshot()).version == BASELINE_VERSION
        assert (await service.pin("2.1.316")).version == "2.1.316"


@pytest.mark.parametrize(
    "status,tag,prerelease", [(503, "v2.1.360", False), (200, "latest", False), (200, "v2.1.360", True)]
)
async def test_failed_discovery_retains_version_with_retry(async_client, monkeypatch, status, tag, prerelease):
    calls = feed(monkeypatch, status=status, tag=tag, prerelease=prerelease)
    now = datetime(2026, 11, 1)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=now)
        state = await service.status()
        assert state.effective.version == BASELINE_VERSION
        assert state.error and state.retry_at == now + version.RETRY_INTERVAL
        assert state.last_checked_at is None
        await service.refresh(now=now + timedelta(minutes=14))
        assert len(calls) == 1


async def test_stale_feed_does_not_downgrade(async_client, monkeypatch):
    feed(monkeypatch, tag="v2.1.200")
    package, _ = build_check(monkeypatch)
    async with SessionLocal() as session:
        service = ClaudeVersionService(session)
        await service.refresh(now=datetime(2026, 11, 1))
        assert (await service.snapshot()).version == BASELINE_VERSION
        row = await session.get(ClaudeVersionState, 1)
        assert row is not None
        assert row.last_changed_at is None
    package.assert_not_awaited()


async def test_pin_api_accepts_only_verified_builds(async_client):
    response = await async_client.get("/api/claude-accounts/version")
    assert response.json()["effective"] == {
        "version": BASELINE_VERSION,
        "sdkVersion": "0.128.0",
        "runtimeVersion": "v26.12.1",
        "verifiedAt": None,
    }
    response = await async_client.patch("/api/claude-accounts/version", json={"version": "2.1.282"})
    assert response.status_code == 200
    assert response.json()["effective"]["sdkVersion"] == "0.112.1"
    assert (await async_client.patch("/api/claude-accounts/version", json={"version": "2.1.280"})).status_code == 400
    assert (await async_client.patch("/api/claude-accounts/version", json={"version": "../bad"})).status_code == 400
    response = await async_client.patch("/api/claude-accounts/version", json={"version": None})
    assert response.json()["effective"]["version"] == BASELINE_VERSION
