from types import SimpleNamespace
from typing import Any


def account_fixture(**fields: Any) -> SimpleNamespace:
    """A lightweight account double with the default model-availability contract."""
    return SimpleNamespace(
        **{
            "all_models": True,
            "selected_models": [],
            "reasoning_restrictions": {},
            "codex_installation_id": None,
            "security_work_authorized": False,
            "turbo_enabled_at": None,
            "turbo_ultrafast": True,
            "turbo_auto_off": True,
            **fields,
        }
    )
