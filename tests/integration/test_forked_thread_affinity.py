"""A forked Codex thread starts on the account its source thread uses now."""

import json

import pytest
from sqlalchemy import select

from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus, RequestLog, StickySession, StickySessionKind
from app.db.session import SessionLocal
from app.modules.antigravity import routing as antigravity_routing
from app.modules.claude.session import NativeSessionOwnership
from app.modules.proxy import service as proxy_service
from app.modules.proxy.affinity import _codex_backend_identity, _codex_session_selection_key
from app.modules.proxy.sticky_repository import StickySessionsRepository
from tests.integration import test_antigravity_accounts as antigravity_fixtures
from tests.integration import test_claude_routing as claude_fixtures
from tests.integration.test_claude_inference import install_upstream as install_claude_upstream
from tests.integration.test_compaction_marker_routing import HEADERS, websocket
from tests.integration.test_proxy_affinity_websocket_observation import SyntheticUpstream

pytestmark = pytest.mark.integration
claude_pool = claude_fixtures.pool
antigravity_pool = antigravity_fixtures.pool

PATH = "/backend-api/codex/responses"
SESSION = HEADERS["session_id"]
FORK_HEADERS = {"session_id": SESSION, "thread-id": "thread-prediction"}
FORK_METADATA = {
    "x-codex-turn-metadata": json.dumps(
        {"thread_source": "composer_predictions", "forked_from_thread_id": "thread-chat"}
    )
}
BODY = {"model": "gpt-6.1-sol", "instructions": "Keep context", "input": "Predict"}


def _thread_key(thread_id: str) -> str:
    key = _codex_backend_identity(FORK_HEADERS, thread_id=thread_id).thread_selection_key
    assert key is not None
    return key


@pytest.fixture
async def moved_chat(async_client):
    """The process started on one account; its chat has since moved to the other."""
    encryptor = TokenEncryptor()
    async with SessionLocal() as session:
        session.add_all(
            Account(
                id=account_id,
                chatgpt_account_id=account_id,
                email=f"{account_id}@example.invalid",
                plan_type="plus",
                access_token_encrypted=encryptor.encrypt("synthetic-access"),
                refresh_token_encrypted=encryptor.encrypt("synthetic-refresh"),
                id_token_encrypted=encryptor.encrypt("synthetic-id"),
                last_refresh=utcnow(),
                status=AccountStatus.ACTIVE,
            )
            for account_id in ("acc-process", "acc-chat")
        )
        await session.commit()
        repository = StickySessionsRepository(session)
        await repository.upsert(
            _codex_session_selection_key(SESSION), "acc-process", kind=StickySessionKind.CODEX_SESSION
        )
        await repository.upsert(_thread_key("thread-chat"), "acc-chat", kind=StickySessionKind.PROMPT_CACHE)
    return async_client


async def _used_accounts(client) -> list[str | None]:
    assert await client._transport.app.state.proxy_service.drain_persistence_tasks(timeout_seconds=5)
    async with SessionLocal() as session:
        return list(await session.scalars(select(RequestLog.account_id).order_by(RequestLog.id)))


async def _rows() -> dict[str, str | None]:
    async with SessionLocal() as session:
        return {row.key: row.account_id for row in await session.scalars(select(StickySession))}


@pytest.mark.parametrize(("metadata", "account_id"), [(FORK_METADATA, "acc-chat"), ({}, "acc-process")])
async def test_http_fork_uses_its_source_threads_account(moved_chat, monkeypatch, metadata, account_id):
    async def stream(payload, *args, **kwargs):
        yield 'data: {"type":"response.completed","response":{"id":"resp_native","status":"completed","output":[]}}\n\n'

    monkeypatch.setattr(proxy_service, "core_stream_responses", stream)
    response = await moved_chat.post(PATH, headers={**FORK_HEADERS, **metadata}, json={**BODY, "stream": True})

    assert response.status_code == 200, response.text
    assert await _used_accounts(moved_chat) == [account_id]
    rows = await _rows()
    assert rows[_thread_key("thread-chat")] == "acc-chat"
    assert rows[_codex_session_selection_key(SESSION)] == "acc-process"
    assert rows[_thread_key("thread-prediction")] == account_id


async def test_websocket_fork_uses_its_source_threads_account(moved_chat, monkeypatch):
    async def connect(*args, **kwargs):
        return SyntheticUpstream()

    monkeypatch.setattr(proxy_service, "connect_responses_websocket", connect)
    fork_thread = [(b"thread-id", b"thread-prediction")]
    async with websocket(moved_chat._transport.app, PATH, fork_thread) as turn:
        for frame in ({"generate": False}, {}):
            result = await turn({**BODY, **frame, "client_metadata": FORK_METADATA})
            assert result["type"] == "response.completed", result

    assert set(await _used_accounts(moved_chat)) == {"acc-chat"}
    assert (await _rows())[_thread_key("thread-chat")] == "acc-chat"


async def _bind_claude(thread_id: str, source_id: str) -> None:
    async with SessionLocal() as session:
        ownership = NativeSessionOwnership(
            session, client_scope="anonymous", conversation_id=thread_id, model=claude_fixtures.MODEL
        )
        await ownership.claim(source_id, replace_source_id=await ownership.owner())


async def _claude_owner(thread_id: str) -> str | None:
    async with SessionLocal() as session:
        return await NativeSessionOwnership(
            session, client_scope="anonymous", conversation_id=thread_id, model=claude_fixtures.MODEL
        ).owner()


async def _bind_antigravity(thread_id: str, source_id: str) -> None:
    async with SessionLocal() as session:
        await antigravity_routing.claim_session(session, "anonymous", thread_id, source_id)
        await session.commit()


async def _antigravity_owner(thread_id: str) -> str | None:
    async with SessionLocal() as session:
        return await antigravity_routing.session_owner(session, "anonymous", thread_id)


async def _fork(client, model: str, thread_id: str) -> None:
    response = await client.post(
        PATH,
        headers={"user-agent": "codex_cli_rs/0.175.0", **FORK_HEADERS, "thread-id": thread_id},
        json={"model": model, "instructions": "Keep context", "input": "Predict", "client_metadata": FORK_METADATA},
    )
    assert response.status_code == 200, response.text


async def _assert_forks_follow_their_source(client, model, accounts, captured, bind, owner, pause_path) -> None:
    first, second = accounts
    for index, account in enumerate(accounts):
        await bind("thread-chat", account)
        await _fork(client, model, f"fork-{index}")
        assert captured[-1][0] == account
        assert await owner(f"fork-{index}") == account
        assert await owner("thread-chat") == account
    # The chat is on the second account now; a fork that already runs elsewhere stays there.
    await _fork(client, model, "fork-0")
    assert captured[-1][0] == first
    paused = await client.patch(f"{pause_path}/{second}", json={"isEnabled": False})
    assert paused.status_code == 200, paused.text
    await _fork(client, model, "fork-2")
    assert captured[-1][0] == first


async def test_claude_fork_uses_its_source_threads_account(async_client, claude_pool, monkeypatch):
    captured, _ = install_claude_upstream(monkeypatch)
    await _assert_forks_follow_their_source(
        async_client,
        claude_fixtures.MODEL,
        claude_pool,
        captured,
        _bind_claude,
        _claude_owner,
        "/api/claude-accounts",
    )


async def test_antigravity_fork_uses_its_source_threads_account(async_client, antigravity_pool, monkeypatch):
    captured = antigravity_fixtures.install_upstream(monkeypatch)
    await _assert_forks_follow_their_source(
        async_client,
        antigravity_fixtures.GEMINI,
        antigravity_pool,
        captured,
        _bind_antigravity,
        _antigravity_owner,
        "/api/antigravity-accounts",
    )
