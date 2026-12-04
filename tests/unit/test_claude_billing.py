import pytest

from app.modules.claude.billing import has_signature, require_intact
from app.modules.claude.credentials import ClaudeError


def test_signature_belongs_only_to_the_leading_billing_line() -> None:
    example = "x-anthropic-billing-header: cch=example;"
    assert has_signature({"system": [{"type": "text", "text": example}]})
    assert not has_signature({"messages": [{"role": "user", "content": example}]})
    assert not has_signature({"system": [{"type": "text", "text": "instructions"}, {"type": "text", "text": example}]})
    assert not has_signature({"system": "x-anthropic-billing-header: cc_version=test;\nexample; cch=example;"})


def test_signed_body_cannot_hide_a_rewrite_behind_duplicate_keys_or_numeric_equality() -> None:
    with pytest.raises(ClaudeError, match="duplicate JSON keys"):
        require_intact(b'{"metadata":{"x":1,"x":2}}', {"metadata": {"x": 2}})
    with pytest.raises(ClaudeError, match="rewritten"):
        require_intact(b'{"stream":1}', {"stream": True})
