from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import aiohttp
import pytest

from app.db.models import AntigravityClientBuild, AntigravityVersionState
from app.db.session import SessionLocal
from app.modules.antigravity import version
from app.modules.antigravity.version import (
    CHECK_INTERVAL,
    RETRY_INTERVAL,
    AntigravityVersionService,
    Manifest,
    RejectedBuild,
    VersionUpdate,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 1)
ARCHIVE = "https://storage.googleapis.com/antigravity-public/antigravity-cli/{version}-1/darwin-arm/cli.tar.gz"


def publish(monkeypatch, release: str, sha: str, result: str | Exception = "1050352594") -> AsyncMock:
    """Publish one build; returns the archive download, which answers with its changelist or an error."""
    manifest = Manifest(version=release, url=ARCHIVE.format(version=release), sha512=sha * 128)
    monkeypatch.setattr(version, "_fetch_manifest", AsyncMock(return_value=manifest))
    download = AsyncMock(side_effect=[result])
    monkeypatch.setattr(version, "_verified_changelist", download)
    return download


@pytest.fixture
async def service(async_client, monkeypatch):
    async with SessionLocal() as session:
        instance = AntigravityVersionService(session)
        publish(monkeypatch, "1.6.1", "a")
        await instance.refresh(now=NOW)
        assert (await instance.snapshot()).version == "1.6.1"
        yield instance


async def test_rejected_archive_is_never_downloaded_again(service, monkeypatch):
    download = publish(monkeypatch, "1.6.2", "b", RejectedBuild("CLI archive has no build changelist stamp"))
    for day in range(1, 4):
        # A manual check downloads it again just as little as the daily one.
        await service.refresh(now=NOW + timedelta(days=day), force=day == 3)
        status = await service.status()
        assert status.effective is not None and status.effective.version == "1.6.1"
        assert status.error is not None and status.error.startswith("CLI 1.6.2 needs review:")
        assert status.retry_at is None
        assert status.last_checked_at == NOW + timedelta(days=day)
    assert download.await_count == 1

    # A rebuilt archive of the same version is another build.
    publish(monkeypatch, "1.6.2", "c")
    await service.refresh(now=NOW + timedelta(days=4))
    status = await service.status()
    assert status.effective is not None and status.effective.version == "1.6.2"
    assert status.error is None
    state = await service.session.get(AntigravityVersionState, 1)
    assert state is not None and state.rejected_sha512 is None


async def test_failed_download_waits_for_the_next_daily_check(service, monkeypatch):
    checked = NOW + timedelta(days=1)
    publish(monkeypatch, "1.6.2", "b", aiohttp.ClientConnectionError())
    await service.refresh(now=checked)
    status = await service.status()
    assert status.retry_at == checked + CHECK_INTERVAL
    assert status.effective is not None and status.effective.version == "1.6.1"
    download = publish(monkeypatch, "1.6.2", "b")
    await service.refresh(now=checked + timedelta(hours=23))
    download.assert_not_awaited()
    await service.refresh(now=checked + CHECK_INTERVAL)
    assert (await service.snapshot()).version == "1.6.2"


async def test_unreachable_manifest_is_retried_soon(service, monkeypatch):
    monkeypatch.setattr(version, "_fetch_manifest", AsyncMock(side_effect=TimeoutError()))
    checked = NOW + timedelta(days=1)
    await service.refresh(now=checked)
    assert (await service.status()).retry_at == checked + RETRY_INTERVAL


async def test_platform_without_a_build_retries_its_download_soon(service, monkeypatch):
    publish(monkeypatch, "1.6.2", "b", RejectedBuild("CLI archive is unreadable"))
    await service.refresh(now=NOW + timedelta(days=1))
    status = await service.update(VersionUpdate(platform="linux_amd64"))
    # The other platform's rejection and wait do not carry over.
    assert (status.effective, status.retry_at, status.error) == (None, None, None)
    publish(monkeypatch, "1.6.2", "c", aiohttp.ClientConnectionError())
    checked = NOW + timedelta(days=1, minutes=1)
    await service.refresh(now=checked)
    assert (await service.status()).retry_at == checked + RETRY_INTERVAL
    publish(monkeypatch, "1.6.2", "c")
    await service.refresh(now=checked + RETRY_INTERVAL)
    assert (await service.snapshot()).platform == "linux_amd64"
    build = await service.session.get(AntigravityClientBuild, "c" * 128)
    assert build is not None and build.platform == "linux_amd64"
