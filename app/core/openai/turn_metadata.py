"""Fields of the Codex ``x-codex-turn-metadata`` JSON that codex-lb reads."""

import json
from collections.abc import Mapping

from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping

CODEX_TURN_METADATA_HEADER = "x-codex-turn-metadata"
COMPOSER_PREDICTIONS_THREAD_SOURCE = "composer_predictions"
MANUAL_PREDICTION_TRIGGER = "manual"


def codex_turn_metadata(client_metadata: JsonValue | None, headers: Mapping[str, str]) -> JsonValue | None:
    """The raw turn metadata of one request.

    A WebSocket frame carries its own copy in ``client_metadata``, which
    outranks the header: the handshake may predate the turn or serve several.
    """
    if is_json_mapping(client_metadata) and CODEX_TURN_METADATA_HEADER in client_metadata:
        return client_metadata[CODEX_TURN_METADATA_HEADER]
    return next((value for key, value in headers.items() if key.lower() == CODEX_TURN_METADATA_HEADER), None)


def _turn_metadata_text(raw_turn_metadata: JsonValue | None, field: str) -> str | None:
    """A string field of the Codex turn metadata.

    Codex sends the turn metadata as a JSON string: the ``x-codex-turn-metadata``
    header over HTTP and the same key inside ``client_metadata`` over WebSocket.
    """
    if not isinstance(raw_turn_metadata, str):
        return None
    try:
        turn_metadata = json.loads(raw_turn_metadata)
    except json.JSONDecodeError:
        return None
    if not is_json_mapping(turn_metadata):
        return None
    value = turn_metadata.get(field)
    return value if isinstance(value, str) else None


def codex_turn_thread_source(raw_turn_metadata: JsonValue | None) -> str | None:
    """The ``thread_source`` a Codex turn declares, e.g. a desktop prediction fork."""
    return _turn_metadata_text(raw_turn_metadata, "thread_source")


def codex_turn_forked_from_thread_id(raw_turn_metadata: JsonValue | None) -> str | None:
    """The thread whose history a forked Codex thread copied. Codex omits it for subagents."""
    return _turn_metadata_text(raw_turn_metadata, "forked_from_thread_id")


def is_composer_prediction_turn(raw_turn_metadata: JsonValue | None) -> bool:
    return codex_turn_thread_source(raw_turn_metadata) == COMPOSER_PREDICTIONS_THREAD_SOURCE


def is_manual_prediction_turn(raw_turn_metadata: JsonValue | None) -> bool:
    """A prediction the user asked for, as opposed to one the client started on its own."""
    return (
        is_composer_prediction_turn(raw_turn_metadata)
        and _turn_metadata_text(raw_turn_metadata, "prediction_trigger") == MANUAL_PREDICTION_TRIGGER
    )
