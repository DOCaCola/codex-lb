from __future__ import annotations

import pytest

from app.modules.proxy.images_observability import _bounded_model_label


@pytest.mark.parametrize(
    ("model", "label"),
    [
        ("gpt-image-2", "gpt-image-2"),
        ("gpt-image-2.6-flare-2026-11-04", "gpt-image-2.6-flare-2026-11-04"),
        ("openai-apikey/gpt-image-2.6-sunburst", "openai-apikey/gpt-image-2.6-sunburst"),
        ("openai-apikey/gpt-5.5", "invalid"),
        ("openai-apikey/openai-apikey/gpt-image-2", "invalid"),
        ("openrouter/gpt-image-2", "invalid"),
        ("dall-e-3", "invalid"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_model_label_is_bounded(model: str | None, label: str) -> None:
    assert _bounded_model_label(model) == label
