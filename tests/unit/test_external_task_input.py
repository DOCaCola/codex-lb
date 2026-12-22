from __future__ import annotations

from copy import deepcopy

import pytest

from app.core.openai.external_task_input import lower_external_task_inputs
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.db.models import ModelSource, ModelSourceModel
from app.modules.proxy.api import _shape_source_responses_payload

pytestmark = pytest.mark.unit

TASK_INPUT: dict[str, JsonValue] = {
    "type": "function_call_output",
    "id": "fc_task",
    "name": "create_thread",
    "namespace": "codex",
    "output": "Delegated task context",
}
IMAGE: JsonValue = {"type": "input_image", "image_url": "data:image/png;base64,aW1hZ2U=", "detail": "high"}


@pytest.mark.parametrize("pairing", [{}, {"call_id": None}, {"call_id": ""}])
@pytest.mark.parametrize(
    ("output", "content"),
    [
        ("Delegated task context", [{"type": "input_text", "text": "Delegated task context"}]),
        (
            [{"type": "output_text", "text": "before"}, IMAGE, {"type": "text", "text": "after"}],
            [{"type": "input_text", "text": "before"}, IMAGE, {"type": "input_text", "text": "after"}],
        ),
    ],
)
def test_task_input_without_a_call_becomes_a_user_message(pairing, output, content):
    payload: dict[str, JsonValue] = {"model": "m", "input": [{**TASK_INPUT, **pairing, "output": output}]}
    original = deepcopy(payload)
    assert lower_external_task_inputs(payload)["input"] == [{"type": "message", "role": "user", "content": content}]
    assert payload == original


@pytest.mark.parametrize(
    "history",
    [
        "plain text input",
        [{**TASK_INPUT, "call_id": "call_1"}],
        [{"type": "function_call_output", "output": "orphaned result"}],
        [{"role": "user", "content": "hello"}],
    ],
)
def test_other_input_is_unchanged(history):
    assert lower_external_task_inputs({"model": "m", "input": history})["input"] == history


@pytest.mark.parametrize(
    ("kind", "converted"), [("openrouter", True), ("openai_apikey", True), ("openai_compatible", False)]
)
def test_only_provider_accounts_receive_the_user_message(kind, converted):
    source = ModelSource(
        id="src",
        name="Source",
        kind=kind,
        is_enabled=True,
        models=[ModelSourceModel(model="m", display_name="M", is_enabled=True)],
    )
    request = ResponsesRequest.model_validate({"model": "m", "instructions": "", "input": [TASK_INPUT], "store": False})
    shaped = _shape_source_responses_payload(request, source, api_key=None)
    items = shaped["input"]
    assert isinstance(items, list) and isinstance(items[0], dict)
    assert items[0]["type"] == ("message" if converted else "function_call_output")
