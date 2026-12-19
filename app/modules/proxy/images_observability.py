from __future__ import annotations

import logging
import re
import time
from typing import Literal

from app.core.metrics.prometheus import (
    PROMETHEUS_AVAILABLE,
    image_request_duration_seconds,
    image_requests_total,
)
from app.modules.openai_api.schemas import OPENAI_API_MODEL_PREFIX

logger = logging.getLogger("app.modules.proxy.api")

ImageRoute = Literal["generations", "edits"]
IMAGE_ROUTE_STARTED_AT_STATE = "_codex_lb_image_route_started_at"
IMAGE_ROUTE_MODEL_STATE = "_codex_lb_image_route_model"
IMAGE_ROUTE_STREAM_STATE = "_codex_lb_image_route_stream"
# OpenAI image model IDs: family, optional variant and optional dated
# snapshot (for example ``gpt-image-2.6-flare-2026-11-04``). The shape keeps
# the metric label bounded while new releases need no code change. A model
# served by an OpenAI API account keeps its source prefix in the label.
_IMAGE_MODEL_LABEL = re.compile(
    rf"({re.escape(OPENAI_API_MODEL_PREFIX)})?gpt-image-\d{{1,2}}(\.\d{{1,2}})?(-[a-z]{{1,16}})?(-\d{{4}}-\d{{2}}-\d{{2}})?"
)


def _bounded_model_label(model: str | None) -> str:
    if model is None or not model:
        return "unknown"
    if _IMAGE_MODEL_LABEL.fullmatch(model):
        return model
    return "invalid"


def record_images_route_observability(
    *,
    route: ImageRoute,
    model: str | None,
    stream: bool,
    status: int,
    outcome: str,
    started_at: float,
) -> None:
    duration_seconds = max(time.perf_counter() - started_at, 0.0)
    model_label = _bounded_model_label(model)
    status_label = str(status)
    stream_label = "true" if stream else "false"
    if PROMETHEUS_AVAILABLE and image_requests_total is not None and image_request_duration_seconds is not None:
        labels = {
            "route": route,
            "model": model_label,
            "stream": stream_label,
            "status": status_label,
            "outcome": outcome,
        }
        image_requests_total.labels(**labels).inc()
        image_request_duration_seconds.labels(**labels).observe(duration_seconds)
    logger.log(
        logging.INFO if status < 400 else logging.WARNING,
        "images_route_complete route=%s model=%s stream=%s status=%s outcome=%s duration_ms=%.2f",
        route,
        model_label,
        stream_label,
        status,
        outcome,
        duration_seconds * 1000.0,
    )
