from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from urllib.parse import parse_qs

import aiohttp
import pytest
from aiohttp import web

from app.db.models import ModelSource
from app.modules.antigravity import client, oauth
from app.modules.antigravity.constants import (
    GO_SKIP_AUTO_HEADERS,
    LOGIN_SCOPE,
    OAUTH_CLIENTS,
    REQUIRED_SCOPES,
    OAuthClient,
)
from app.modules.antigravity.version import ClientIdentity
from app.modules.model_sources import forwarding

pytestmark = pytest.mark.unit

IDENTITY = ClientIdentity("1.4.10", "123", "darwin_arm64")
TOKEN = b'{"access_token":"access","expires_in":3600,"refresh_token":"refresh","token_type":"Bearer"}'
CLI_HEADERS = {"host", "user-agent", "authorization", "content-type", "accept-encoding", "content-length"}
# The unified client's tokens name their account track; a consumer client's token never does.
ACCOUNT_TRACK: dict[OAuthClient, dict[str, str]] = {
    "consumer": {},
    "unified": {"x-aicode-account-track": "consumer"},
}


@pytest.fixture
async def upstream(unused_tcp_port, monkeypatch) -> AsyncIterator[tuple[str, list[dict[str, str]]]]:
    """A local Cloud Code / Google OAuth stand-in recording each request's headers as sent."""
    received: list[dict[str, str]] = []

    async def answer(request: web.Request) -> web.Response:
        received.append(dict(request.headers))
        body = TOKEN if request.path == "/token" else b'{"ok":true}'
        return web.Response(body=body, content_type="application/json")

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    base = f"http://127.0.0.1:{unused_tcp_port}"
    session = aiohttp.ClientSession()

    @contextlib.asynccontextmanager
    async def lease() -> AsyncIterator[aiohttp.ClientSession]:
        yield session

    for module in (client, oauth, forwarding):
        monkeypatch.setattr(module, "lease_model_source_session", lease)
    monkeypatch.setattr(client, "CLOUD_CODE_BASE_URL", base)
    monkeypatch.setattr(oauth, "TOKEN_URL", f"{base}/token")
    try:
        yield base, received
    finally:
        await session.close()
        await runner.cleanup()


def _names(headers: dict[str, str]) -> set[str]:
    return {name.lower() for name in headers}


def _assert_cli_headers(headers: dict[str, str], oauth_client: OAuthClient) -> None:
    track = ACCOUNT_TRACK[oauth_client]
    assert _names(headers) == CLI_HEADERS | track.keys()
    assert {name.lower(): value for name, value in headers.items() if name.lower().startswith("x-")} == track


@pytest.mark.asyncio
@pytest.mark.parametrize("oauth_client", ["consumer", "unified"])
async def test_cloud_code_calls_carry_only_the_cli_headers(upstream, oauth_client: OAuthClient) -> None:
    _, received = upstream
    await client.CloudCodeClient(IDENTITY, oauth_client).call("loadCodeAssist", "token", {"metadata": {}})
    (headers,) = received
    _assert_cli_headers(headers, oauth_client)


@pytest.mark.asyncio
async def test_token_refresh_sends_no_accept_header(upstream) -> None:
    _, received = upstream
    await oauth.refresh("refresh", "consumer")
    (headers,) = received
    assert "accept" not in _names(headers)
    assert headers["User-Agent"] == oauth.GO_USER_AGENT


@pytest.mark.asyncio
@pytest.mark.parametrize("oauth_client", ["consumer", "unified"])
async def test_prepared_stream_carries_only_the_cli_headers(upstream, oauth_client: OAuthClient) -> None:
    base, received = upstream
    source = ModelSource(id="src-1", name="Antigravity", kind="antigravity", base_url=base)
    stack, response, _ = await forwarding._open_source_stream(
        source,
        "/v1internal:streamGenerateContent?alt=sse",
        {"request": {}},
        encryptor=None,
        prepared_headers=client.native_headers("token", IDENTITY, oauth_client),
        skip_auto_headers=GO_SKIP_AUTO_HEADERS,
        first_frame_deadline_seconds=None,
        compact_json=True,
    )
    await stack.aclose()
    assert response.status == 200
    (headers,) = received
    _assert_cli_headers(headers, oauth_client)


@pytest.fixture
async def google(unused_tcp_port, monkeypatch) -> AsyncIterator[tuple[list[str], list[dict[str, str]]]]:
    """Google's token endpoint: each entry of the first list is the scope of one answer."""
    scopes: list[str] = []
    forms: list[dict[str, str]] = []

    async def token(request: web.Request) -> web.Response:
        forms.append({name: values[0] for name, values in parse_qs(await request.text()).items()})
        body = {
            "access_token": f"access-{len(forms)}",
            "expires_in": 3600,
            "scope": scopes.pop(0),
            **({"refresh_token": "granted"} if forms[-1]["grant_type"] == "authorization_code" else {}),
        }
        return web.Response(text=json.dumps(body), content_type="application/json")

    app = web.Application()
    app.router.add_post("/token", token)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    session = aiohttp.ClientSession()

    @contextlib.asynccontextmanager
    async def lease() -> AsyncIterator[aiohttp.ClientSession]:
        yield session

    monkeypatch.setattr(oauth, "lease_model_source_session", lease)
    monkeypatch.setattr(oauth, "TOKEN_URL", f"http://127.0.0.1:{unused_tcp_port}/token")
    try:
        yield scopes, forms
    finally:
        await session.close()
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_scope", "grants", "access_token"),
    [
        (LOGIN_SCOPE, ["authorization_code", "refresh_token"], "access-2"),
        (" ".join(REQUIRED_SCOPES), ["authorization_code"], "access-1"),
    ],
    ids=["login-scope-only", "full-scopes"],
)
async def test_sign_in_ends_with_a_token_for_the_api_scopes(google, login_scope, grants, access_token) -> None:
    scopes, forms = google
    scopes += [login_scope, " ".join(REQUIRED_SCOPES)]
    credentials = await oauth.exchange(oauth.PKCE(state="state", verifier="verifier"), "code")
    assert [form["grant_type"] for form in forms] == grants
    assert {form["client_id"] for form in forms} == {OAUTH_CLIENTS["unified"].client_id}
    assert credentials.access_token.get_secret_value() == access_token
    assert credentials.refresh_token.get_secret_value() == "granted"
    assert credentials.oauth_client == "unified"


@pytest.mark.asyncio
@pytest.mark.parametrize("oauth_client", ["consumer", "unified"])
async def test_refresh_uses_the_client_that_issued_the_grant(google, oauth_client: OAuthClient) -> None:
    scopes, forms = google
    scopes.append("")
    credentials = await oauth.refresh("refresh", oauth_client)
    assert forms[0]["client_id"] == OAUTH_CLIENTS[oauth_client].client_id
    assert credentials.oauth_client == oauth_client
