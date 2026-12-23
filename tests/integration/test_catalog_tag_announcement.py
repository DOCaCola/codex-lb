"""WebSocket turns announce the tag of the catalog that ``/models`` serves the same client.

Codex downloads the whole catalog again whenever the two differ.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import app.modules.proxy.api as proxy_api_module
import app.modules.proxy.service as proxy_module
from app.core.usage.account_limits import AccountUsageLimitState
from app.modules.proxy.account_cache import RoutingAvailabilityCache
from app.modules.proxy.catalog_tag import get_catalog_tag_cache
from app.modules.usage.authorization import OwnerAuthorization, OwnerAuthorizationKind
from tests.account_helpers import account_fixture
from tests.integration.test_proxy_websocket_responses import (
    _FakeUpstreamMessage,
    _SequencedUpstreamWebSocket,
    _websocket_response_batch,
)

pytestmark = pytest.mark.integration

_VERSION = "0.179.0"
_USER_AGENT = f"Codex Desktop/{_VERSION} (Mac OS 26.1.0; arm64) unknown"


def _turn(response_id: str) -> list[_FakeUpstreamMessage]:
    metadata = {
        "type": "codex.response.metadata",
        "headers": {"x-models-etag": '"upstream"', "x-reasoning-included": "true"},
    }
    return [_FakeUpstreamMessage("text", text=json.dumps(metadata)), *_websocket_response_batch(response_id)]


def _connect_to(monkeypatch, upstream: _SequencedUpstreamWebSocket) -> None:
    async def connect(self, headers, **kwargs):
        return account_fixture(id="acct_catalog_tag"), upstream

    # The faked account is not stored, so both stored-account checks would refuse it.
    async def skip_refresh(self) -> None:
        return None

    async def authorize(self, account_id: str) -> OwnerAuthorization:
        return OwnerAuthorization(OwnerAuthorizationKind.ALLOWED, AccountUsageLimitState.DISABLED)

    monkeypatch.setattr(proxy_module.ProxyService, "_connect_proxy_websocket", connect)
    monkeypatch.setattr(RoutingAvailabilityCache, "refresh_from_db", skip_refresh)
    monkeypatch.setattr(proxy_module.LoadBalancer, "authorize_account_fresh", authorize)


def _announced_headers(websocket) -> dict[str, str]:
    websocket.send_text(json.dumps({"type": "response.create", "model": "gpt-5.6-sol", "input": "hi"}))
    events = [json.loads(websocket.receive_text()) for _ in range(3)]
    assert [event["type"] for event in events[1:]] == ["response.created", "response.completed"]
    return events[0]["headers"]


@pytest.mark.parametrize("path", ["/backend-api/codex/responses", "/v1/responses"])
def test_turns_announce_the_tag_of_the_served_catalog(app_instance, monkeypatch, path) -> None:
    _connect_to(monkeypatch, _SequencedUpstreamWebSocket([], deferred_message_batches=[_turn("r1"), _turn("r2")]))
    models_path = path.replace("/responses", f"/models?client_version={_VERSION}")

    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        settings = client.put(
            "/api/settings",
            json={
                "stickyThreadsEnabled": False,
                "preferEarlierResetAccounts": False,
                "totpRequiredOnLogin": False,
                "apiKeyAuthEnabled": True,
            },
        )
        assert settings.status_code == 200, settings.text
        key = client.post("/api/api-keys/", json={"name": "catalog tag"}).json()
        headers = {"Authorization": f"Bearer {key['key']}", "User-Agent": _USER_AGENT}

        with client.websocket_connect(f"ws://localhost{path}", headers=headers) as websocket:
            first = _announced_headers(websocket)
            served = client.get(models_path, headers=headers)
            assert served.headers["etag"].startswith('W/"')
            assert first == {"x-models-etag": served.headers["etag"], "x-reasoning-included": "true"}
            assert client.get(models_path, headers=headers).headers["etag"] == served.headers["etag"]

            # The open connection still holds the key as it was at the handshake.
            changed = client.patch(f"/api/api-keys/{key['id']}", json={"allowedModels": ["gpt-5.6-sol"]})
            assert changed.status_code == 200, changed.text
            get_catalog_tag_cache().clear()
            second = _announced_headers(websocket)

        restricted = client.get(models_path, headers=headers).headers["etag"]
        assert second["x-models-etag"] == restricted != served.headers["etag"]


@pytest.mark.parametrize("path", ["/backend-api/codex/models", "/v1/models"])
async def test_an_unchanged_catalog_is_not_sent_again(async_client, path) -> None:
    url = f"{path}?client_version={_VERSION}"
    served = await async_client.get(url)
    assert served.status_code == 200

    unchanged = await async_client.get(url, headers={"If-None-Match": served.headers["etag"]})
    assert (unchanged.status_code, unchanged.content) == (304, b"")
    for name in ("etag", "cache-control", "vary"):
        assert unchanged.headers[name] == served.headers[name]

    changed = await async_client.get(url, headers={"If-None-Match": 'W/"older"'})
    assert (changed.status_code, changed.content) == (200, served.content)


def test_a_failed_catalog_build_does_not_fail_the_turn(app_instance, monkeypatch, caplog) -> None:
    _connect_to(monkeypatch, _SequencedUpstreamWebSocket([], deferred_message_batches=[_turn("r1")]))

    async def fail(*args, **kwargs):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(proxy_api_module, "_build_codex_models_response_body", fail)

    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        with client.websocket_connect(
            "ws://localhost/backend-api/codex/responses", headers={"User-Agent": _USER_AGENT}
        ) as websocket:
            assert _announced_headers(websocket) == {"x-reasoning-included": "true"}

    assert "codex_catalog_tag_unavailable" in caplog.text
