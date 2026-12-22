"""Wire constants of the native Antigravity CLI (agy 1.4.10 capture, 2026-10-29)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ANTIGRAVITY_KIND = "antigravity"
# Client-facing model prefix; keeps Claude-on-Antigravity apart from native Claude sources.
MODEL_PREFIX = "antigravity/"

CLOUD_CODE_BASE_URL = "https://daily-cloudcode-pa.googleapis.com"
API_VERSION = "v1internal"

OAuthClient = Literal["consumer", "unified"]


@dataclass(frozen=True)
class OAuthClientProfile:
    """A public installed-application OAuth client embedded in the Antigravity clients."""

    client_id: str
    client_secret: str
    # Cloud Code needs the account track with tokens of the unified client only.
    api_headers: tuple[tuple[str, str], ...] = ()


# A refresh token belongs to the client that issued it. CLI 1.6.1 and newer sign in with the unified
# client; accounts enrolled before keep the consumer client (CLIProxyAPI #9245).
OAUTH_CLIENTS: dict[OAuthClient, OAuthClientProfile] = {
    "consumer": OAuthClientProfile(
        client_id="1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com",
        client_secret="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",
    ),
    "unified": OAuthClientProfile(
        client_id="884354919052-36trc1jjb3tguiac32ov6cod268c5blh.apps.googleusercontent.com",
        client_secret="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",
        api_headers=(("X-Aicode-Account-Track", "consumer"),),
    ),
}
LOGIN_CLIENT: OAuthClient = "unified"
LOGIN_SCOPE = "https://www.googleapis.com/auth/flexible-api"
# What enrollment and inference use; a token without them is exchanged for the grant's full scope set.
REQUIRED_SCOPES = frozenset(
    {"https://www.googleapis.com/auth/cloud-platform", "https://www.googleapis.com/auth/userinfo.email"}
)
AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
# The CLI's remote (SSH) flow: Google redirects here and the operator pastes the code back.
REDIRECT_URI = "https://antigravity.google/oauth-callback"

MANIFEST_URL = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/{platform}.json"
PLATFORMS = ("darwin_arm64", "darwin_amd64", "linux_arm64", "linux_amd64", "windows_amd64", "windows_arm64")
DEFAULT_PLATFORM = "darwin_arm64"

# Go's net/http sends no Accept header; aiohttp would add "Accept: */*" to every native request.
GO_SKIP_AUTO_HEADERS = frozenset({"Accept"})

# Thought-signature sentinel accepted for Gemini function calls without a valid signature.
SKIP_SIGNATURE = "skip_thought_signature_validator"
