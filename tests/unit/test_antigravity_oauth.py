from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.core.crypto import TokenEncryptor
from app.modules.antigravity.constants import LOGIN_SCOPE, OAUTH_CLIENTS, REDIRECT_URI
from app.modules.antigravity.errors import AntigravityError
from app.modules.antigravity.oauth import (
    PKCE,
    ImportedGrant,
    decrypt_credentials,
    encrypt_credentials,
    imported_grant,
    pasted_code,
)
from app.modules.antigravity.schemas import Credentials


def test_authorization_url_is_the_cli_remote_flow() -> None:
    flow = PKCE(state="s" * 43, verifier="v" * 64)
    query = parse_qs(urlparse(flow.authorization_url).query)
    assert query["client_id"] == [OAUTH_CLIENTS["unified"].client_id]
    assert query["scope"] == [LOGIN_SCOPE]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"]
    assert query["state"] == ["s" * 43]


def test_pasted_callback_url_is_bound_to_state() -> None:
    url = REDIRECT_URI + "?state=abc&code=4/0Ab-code"
    assert pasted_code(url, "abc") == "4/0Ab-code"
    assert pasted_code("  4/0Ab-code  ", "abc") == "4/0Ab-code"
    with pytest.raises(AntigravityError, match="state"):
        pasted_code(url, "other")
    with pytest.raises(AntigravityError, match="callback URL"):
        pasted_code("https://example.com/oauth-callback?state=abc&code=x", "abc")
    with pytest.raises(AntigravityError, match="no authorization code"):
        pasted_code(REDIRECT_URI + "?state=abc", "abc")
    with pytest.raises(AntigravityError, match="required"):
        pasted_code("two words", "abc")


@pytest.mark.parametrize(
    "document",
    [
        {"type": "antigravity", "refresh_token": "1//r"},
        {"token": {"refreshToken": "1//r"}},
        {"type": "google", "token": {"refresh_token": "1//r"}, "refresh_token": "1//r"},
    ],
)
def test_unmarked_credential_files_belong_to_the_consumer_client(document: dict[str, object]) -> None:
    assert imported_grant(document) == ImportedGrant("1//r", "consumer")


@pytest.mark.parametrize(
    "marker",
    [{"oauth_client": "unified"}, {"unified": True}, {"client_id": OAUTH_CLIENTS["unified"].client_id}],
)
def test_marked_credential_files_belong_to_the_unified_client(marker: dict[str, object]) -> None:
    document = {"type": "antigravity", "refresh_token": "1//r", **marker}
    assert imported_grant(document) == ImportedGrant("1//r", "unified")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"type": "claude", "refresh_token": "1//r"}, "another provider"),
        ({"access_token": "ya29"}, "no refresh token"),
        ({"refresh_token": "a", "token": {"refresh_token": "b"}}, "conflicting"),
    ],
)
def test_imported_grant_rejections(document: dict[str, object], message: str) -> None:
    with pytest.raises(AntigravityError, match=message):
        imported_grant(document)


def test_stored_credentials_keep_their_issuing_client() -> None:
    encryptor = TokenEncryptor(key=Fernet.generate_key())
    credentials = Credentials(
        access_token=SecretStr("access"),
        refresh_token=SecretStr("refresh"),
        expires_at=datetime.now(UTC),
        oauth_client="unified",
    )
    assert decrypt_credentials(encrypt_credentials(credentials, encryptor), encryptor).oauth_client == "unified"
    # Accounts enrolled before the unified client stored no client.
    earlier = '{"access_token":"access","refresh_token":"refresh","expires_at":"2026-12-01T00:00:00Z"}'
    assert decrypt_credentials(encryptor.encrypt(earlier), encryptor).oauth_client == "consumer"
