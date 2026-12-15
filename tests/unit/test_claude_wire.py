import gzip
import logging

import pytest

from app.modules.claude import wire
from app.modules.claude.failover import SendBudget
from app.modules.model_sources.forwarding import ModelSourceForwardingError

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def gzip_enabled(monkeypatch):
    monkeypatch.setattr(wire._LATCH, "off", False)


def _error(status: int, message: str = "rejected", **headers: str) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=status,
        payload={"type": "error", "error": {"type": "invalid_request_error", "message": message}},
        upstream_status_code=status,
        upstream_headers=headers,
    )


def _plain(chars: int) -> bytes:
    text = wire.serialize({"messages": ""})
    return wire.serialize({"messages": "é" * (chars - len(text.decode()))})


def test_serialize_matches_json_stringify():
    assert wire.serialize({"a": [1, {"b": "é"}]}) == '{"a":[1,{"b":"é"}]}'.encode()


async def test_bodies_below_threshold_stay_plain():
    plain = _plain(wire.GZIP_MIN_CHARS - 1)
    assert len(plain) > wire.GZIP_MIN_CHARS

    body = await wire.encode(plain)

    assert body.gzip is False and body.data is plain
    assert body.headers({"content-type": "application/json"}) == {"content-type": "application/json"}


async def test_bodies_from_threshold_are_gzipped():
    plain = _plain(wire.GZIP_MIN_CHARS)

    body = await wire.encode(plain)

    assert body.gzip is True
    assert gzip.decompress(body.data) == plain
    assert body.headers({"content-type": "application/json"}) == {
        "content-type": "application/json",
        "content-encoding": "gzip",
    }


@pytest.mark.parametrize(
    ("error", "rejection"),
    [
        (_error(415), "non_anthropic_rejection"),
        (_error(403, **{"request-id": "proxy-7"}), "non_anthropic_rejection"),
        (_error(400, "The request body is not valid JSON: x", **{"request-id": "req_1"}), "invalid_json_at_origin"),
        (
            _error(400, "Failed to parse request: could not parse request body as JSON", **{"cf-ray": "1-FRA"}),
            "invalid_json_at_origin",
        ),
        (_error(400, "prompt is too long", **{"request-id": "req_1"}), None),
        (_error(403, **{"cf-ray": "1-FRA"}), None),
        (_error(413), None),
        (_error(500), None),
    ],
)
def test_encoding_rejection_follows_claude_code(error, rejection):
    assert wire.encoding_rejection(error) == rejection


async def test_rejected_gzip_is_resent_uncompressed_once_and_latched_off(caplog):
    plain = _plain(wire.GZIP_MIN_CHARS)
    budget = SendBudget(remaining=2)
    sent: list[wire.WireBody] = []

    async def attempt(body: wire.WireBody) -> str:
        sent.append(body)
        if body.gzip:
            raise _error(415)
        return "ok"

    with caplog.at_level(logging.WARNING, logger=wire.__name__):
        assert await wire.send(await wire.encode(plain), budget, "src", attempt) == "ok"

    assert [body.gzip for body in sent] == [True, False]
    assert sent[1].data == plain
    assert budget.remaining == 1
    assert "kind=non_anthropic_rejection" in caplog.text
    assert (await wire.encode(plain)).gzip is False


async def test_other_errors_are_not_resent():
    budget = SendBudget(remaining=2)
    sent: list[wire.WireBody] = []

    async def attempt(body: wire.WireBody) -> str:
        sent.append(body)
        raise _error(400, "prompt is too long", **{"request-id": "req_1"})

    with pytest.raises(ModelSourceForwardingError):
        await wire.send(await wire.encode(_plain(wire.GZIP_MIN_CHARS)), budget, "src", attempt)

    assert len(sent) == 1 and budget.remaining == 2
    assert wire._LATCH.off is False


async def test_rejection_without_budget_is_returned():
    async def attempt(body: wire.WireBody) -> str:
        raise _error(415)

    with pytest.raises(ModelSourceForwardingError):
        await wire.send(await wire.encode(_plain(wire.GZIP_MIN_CHARS)), SendBudget(remaining=0), "src", attempt)

    assert wire._LATCH.off is False
