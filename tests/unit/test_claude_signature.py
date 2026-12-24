import base64

import pytest

from app.modules.claude.signature import thinking_kind
from tests.claude_json_helpers import claude_signature, protobuf_field


@pytest.mark.parametrize("kind", ["thinking", "narration"])
def test_signature_states_its_block_kind(kind):
    assert thinking_kind(claude_signature(kind)) == kind


def test_missing_base64_padding_is_accepted():
    signature = claude_signature("thinking")
    assert signature.endswith("=")
    assert thinking_kind(signature.rstrip("=")) == "thinking"


def _encoded(message: bytes) -> str:
    return base64.b64encode(message).decode()


@pytest.mark.parametrize(
    "signature",
    [
        "",
        "sig-update",
        "sïgnature",
        claude_signature("something-new"),
        _encoded(b"\x08\x04"),
        _encoded(protobuf_field(2, protobuf_field(1, b"\x08\x10"))),
        _encoded(b"\x12\x7f\x0a"),
        _encoded(b"\x12"),
        _encoded(b"\xff" * 12),
        _encoded(b"\x0b"),
    ],
    ids=[
        "empty",
        "not-base64",
        "not-ascii",
        "unknown-kind",
        "no-container",
        "no-kind",
        "truncated-field",
        "truncated-varint",
        "overlong-varint",
        "group-wire-type",
    ],
)
def test_unreadable_signature_has_no_kind(signature):
    assert thinking_kind(signature) is None
