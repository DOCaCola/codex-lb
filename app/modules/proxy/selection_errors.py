from __future__ import annotations

from typing import Protocol

from app.core.balancer.logic import ACCOUNT_USAGE_LIMIT_REACHED_ERROR_CODE
from app.core.clients.proxy import ProxyResponseError
from app.core.errors import OpenAIErrorEnvelope, openai_error
from app.core.resilience.overload import is_local_overload_error_code

USAGE_LIMIT_REACHED = "usage_limit_reached"
# OpenAI's catalog offers the model to no pooled account. Request logs keep this
# local code; clients receive the standard ``model_not_found``.
MODEL_NOT_OFFERED = "model_not_offered"


class SelectionFailure(Protocol):
    error_message: str | None
    error_code: str | None
    resets_at: int | None


def selection_failure_response(selection: SelectionFailure) -> tuple[int, OpenAIErrorEnvelope]:
    """Map an account-selection failure to its externally visible HTTP response.

    The ``usage_limit_reached`` mapping is strictly for upstream usage/quota
    exhaustion of the whole eligible pool. Local capacity codes (account caps,
    admission gates, fair-share throttles) resolve against the canonical
    ``LOCAL_OVERLOAD_CODES`` registry so they keep their stable 429
    ``rate_limit_error`` contract and are never reclassified as upstream usage
    exhaustion or collapsed into a generic 503.
    """
    code = selection.error_code or "no_accounts"
    message = selection.error_message or "No active accounts available"
    if code == MODEL_NOT_OFFERED:
        # Retrying cannot succeed. Codex ends the turn on this code, or compacts
        # with the newly selected model when the old one is gone.
        return 404, openai_error("model_not_found", message, error_type="invalid_request_error", param="model")
    if code == USAGE_LIMIT_REACHED:
        return (
            429,
            openai_error(
                code,
                message,
                error_type=USAGE_LIMIT_REACHED,
                resets_at=selection.resets_at,
            ),
        )
    if code == ACCOUNT_USAGE_LIMIT_REACHED_ERROR_CODE or is_local_overload_error_code(code):
        return 429, openai_error(code, message, error_type="rate_limit_error")
    return 503, openai_error(code, message)


def selection_failure_error(selection: SelectionFailure) -> ProxyResponseError:
    """The mapped response as an error that keeps the local code for request logs."""
    status_code, payload = selection_failure_response(selection)
    return ProxyResponseError(status_code, payload, upstream_error_code=selection.error_code)


NO_UPSTREAM_ATTEMPT_HEADER = "X-Codex-LB-No-Upstream-Attempt"


class UnattemptedSelectorError(ProxyResponseError):
    """Local selector refusal with proof that this whole stream never entered an upstream attempt."""


class UnattemptedSelectorEvent(str):
    """The same trusted provenance on an existing SSE terminal, without changing its wire body."""


def unattempted_selector_headers(value: ProxyResponseError | str) -> dict[str, str]:
    """Only local types carry proof; upstream/client headers, payloads and error strings never do."""
    if isinstance(value, (UnattemptedSelectorError, UnattemptedSelectorEvent)):
        return {NO_UPSTREAM_ATTEMPT_HEADER: "1"}
    return {}
