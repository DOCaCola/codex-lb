"""Client billing metadata belongs to the original native Messages body."""

import json
import re

from app.core.types import JsonValue
from app.modules.claude.credentials import ClaudeError

BILLING_PREFIX = "x-anthropic-billing-header:"


def billing_text(system: JsonValue) -> str | None:
    if isinstance(system, list) and system and isinstance(system[0], dict) and system[0].get("type") == "text":
        system = system[0].get("text")
    return system if isinstance(system, str) and system.startswith(BILLING_PREFIX) else None


def has_signature(body: dict[str, JsonValue]) -> bool:
    text = billing_text(body.get("system"))
    if text is None:
        return False
    fields = text[len(BILLING_PREFIX) :].partition("\n")[0]
    return re.search(r"(?:^|;)\s*cch\s*=", fields) is not None


def require_intact(raw: bytes, projected: dict[str, JsonValue]) -> None:
    def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ClaudeError("Signed Claude body with duplicate JSON keys is unsupported")
        return value

    original = json.loads(raw, object_pairs_hook=unique_object)
    if json.dumps(original) != json.dumps(projected):
        raise ClaudeError("Signed Claude request is unsupported when model, session or body must be rewritten")
