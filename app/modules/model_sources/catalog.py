from __future__ import annotations

import json

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
    MODEL_SOURCE_KIND_SUBSCRIPTION,
    ReasoningLevel,
    UpstreamModel,
    get_model_registry,
    is_codex_shell_command_model,
)
from app.core.openai.prediction_modes import PredictionMode
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.db.models import ModelSource, ModelSourceModel

DEFAULT_SOURCE_CONTEXT_WINDOW = 128_000
# Sources whose catalog is synchronized from an account rather than written by an operator.
_CATALOG_SOURCE_KINDS = frozenset(
    {MODEL_SOURCE_KIND_OPENAI_COMPATIBLE, "openrouter", "openai_apikey", "claude", "antigravity"}
)
# Sources serving Chat Completions on their own wire (translating adapters serve it through Responses).
_CHAT_WIRE_SOURCE_KINDS = frozenset({MODEL_SOURCE_KIND_OPENAI_COMPATIBLE, "openrouter", "openai_apikey"})
# Account sources Codex chats run on. A prediction spends their quota or credit.
_PREDICTION_SOURCE_KINDS = frozenset({"claude", "antigravity", "openrouter"})

# ``web_search_preview`` is the legacy alias for ``web_search``; request
# validation normalizes it, but accept both here so operator opt-in covers
# payloads regardless of normalization order.
_SEARCH_TOOL_TYPES = frozenset({"web_search", "web_search_preview"})


def source_models_to_upstream_models(sources: list[ModelSource]) -> list[UpstreamModel]:
    models: list[UpstreamModel] = []
    for source in sources:
        if not source.is_enabled:
            continue
        if source.kind not in _CATALOG_SOURCE_KINDS:
            continue
        for source_model in source.models:
            if not source_model.is_enabled:
                continue
            models.append(_to_upstream_model(source, source_model))
    return models


def is_image_only_source_model(model: UpstreamModel) -> bool:
    """A synchronized image model: served on the Images routes, never on Responses or Chat."""
    return "image" in model.raw and not (
        is_json_list(modalities := model.raw.get("output_modalities")) and "text" in modalities
    )


def is_codex_backend_catalog_model(model: UpstreamModel) -> bool:
    return model.supported_in_api or is_codex_shell_command_model(model)


def default_prediction_mode(model: UpstreamModel) -> PredictionMode | None:
    """How Codex predicts for ``model`` unless the operator decides otherwise; ``None`` where it can't."""
    if model.source_kind == MODEL_SOURCE_KIND_SUBSCRIPTION:
        return PredictionMode.AUTOMATIC
    if (
        model.source_kind in _PREDICTION_SOURCE_KINDS
        and model.raw.get("supports_streaming") is True
        and not is_image_only_source_model(model)
    ):
        return PredictionMode.ON_DEMAND
    return None


def native_redirect_targets() -> dict[str, UpstreamModel]:
    registry = get_model_registry()
    return {
        slug: model
        for slug, model in registry.get_models_with_fallback().items()
        if is_codex_backend_catalog_model(model) and not registry.is_suppressed_model(slug)
    }


async def source_redirect_targets(*, require_responses: bool = False) -> dict[str, UpstreamModel]:
    from app.db.session import get_background_session
    from app.modules.model_sources.repository import ModelSourcesRepository

    async with get_background_session() as session:
        sources = await ModelSourcesRepository(session).list_enabled_sources()
        models = source_models_to_upstream_models(
            [
                source
                for source in sources
                if source.supports_responses
                or (
                    not require_responses
                    and source.supports_chat_completions
                    and source.kind in _CHAT_WIRE_SOURCE_KINDS
                )
            ]
        )
    targets: dict[str, UpstreamModel] = {}
    for model in models:
        if not is_image_only_source_model(model) and (
            not require_responses or model.raw.get("supports_streaming") is True
        ):
            targets.setdefault(model.slug, model)
    return targets


async def image_redirect_targets() -> dict[str, UpstreamModel]:
    """Image models an image redirect may serve: OpenAI API image models take the native Images body unchanged."""
    from app.db.session import get_background_session
    from app.modules.model_sources.repository import ModelSourcesRepository

    async with get_background_session() as session:
        sources = await ModelSourcesRepository(session).list_enabled_sources()
        models = source_models_to_upstream_models([source for source in sources if source.kind == "openai_apikey"])
    return {model.slug: model for model in models if is_image_only_source_model(model)}


# The image models clients request natively, such as Codex's image backend.
IMAGE_REDIRECT_SOURCE_PREFIX = "gpt-image-"
# The image model Codex's image backend requests, and the Images routes' default.
DEFAULT_IMAGE_MODEL = "gpt-image-2"


async def list_redirect_target_catalogue() -> dict[str, UpstreamModel]:
    targets = native_redirect_targets()
    for slug, model in (await source_redirect_targets()).items():
        targets.setdefault(slug, model)
    return targets


def _to_upstream_model(source: ModelSource, source_model: ModelSourceModel) -> UpstreamModel:
    raw = _raw_metadata(source_model)
    # Operator-side request override config is applied server-side at forwarding
    # time (see source_model_request_overrides); it must never reach the
    # client-visible catalog payloads built from UpstreamModel.raw.
    raw.pop("source_request_overrides", None)
    raw.pop("allowed_reasoning_efforts", None)
    # Source models advertise their real capacity as both the default and the
    # ceiling; the Settings model catalogue may lower the reported window. The
    # Codex client derives compaction from that window (90%), as it does for
    # OpenAI's own catalog, so no compaction threshold is advertised here.
    context_window = source_model.context_window or DEFAULT_SOURCE_CONTEXT_WINDOW
    raw["max_context_window"] = context_window
    if source.kind in ("claude", "antigravity"):
        raw["effective_context_window_percent"] = 95
        # The Claude and Antigravity adapters project Codex's grammar-format apply_patch tool,
        # and Codex registers that tool only for catalogs advertising it.
        raw["apply_patch_tool_type"] = "freeform"
        # Message-based subagents: reports travel as portable plaintext agent messages.
        raw["multi_agent_version"] = "v2"
        # Codex then defers MCP tools behind its client tool_search. The Claude adapter maps it onto
        # Anthropic's deferred tools, so the tool list stays identical across a thread's side chats and
        # loading a tool keeps the prompt cache; Antigravity declares loaded tools like any other.
        raw["supports_search_tool"] = True
        # Codex then offers its tools through code mode, as for its own models: one JavaScript
        # exec batching dependent calls. The adapters add the code-mode contract.
        raw["tool_mode"] = "code_mode_only"
    raw.setdefault("visibility", "list")
    raw.setdefault("shell_type", "shell_command")
    raw.setdefault("truncation_policy", {"mode": "tokens", "limit": 10_000})
    raw.setdefault("include_skills_usage_instructions", False)
    raw.setdefault("supports_image_detail_original", False)
    raw.setdefault("supports_search_tool", False)
    raw.setdefault("use_responses_lite", False)
    raw.setdefault("experimental_supported_tools", [])
    if source_model.max_output_tokens is not None:
        raw["max_output_tokens"] = source_model.max_output_tokens
    raw["supports_streaming"] = source_model.supports_streaming
    # source_kind/source_id stay on the UpstreamModel fields only: raw is
    # copied into client-visible payloads (codex models "extra"), and internal
    # source identifiers must not leak to proxy clients.
    raw["model_provider"] = "codex-lb"

    input_modalities = ("text", "image") if source_model.supports_vision else ("text",)
    display_name = source_model.display_name or source_model.model
    supported_parameters = raw.get("supported_parameters")
    supports_parallel_tools = source_model.supports_tools and (
        source.kind != "openrouter"
        or (is_json_list(supported_parameters) and "parallel_tool_calls" in supported_parameters)
    )
    # The dashboard's single Reasoning switch is the master gate: it is the
    # only reasoning control an operator has in the UI, so a model with it off
    # must not advertise efforts it will never be allowed to use. Keeping the
    # switch authoritative is what lets the Codex catalog, /v1/models and the
    # dashboard checkbox agree; deriving levels regardless would advertise a
    # capability the chat sanitizer then strips.
    reasoning_opted_in = raw.get("supports_reasoning") is True
    reasoning_levels = _reasoning_levels_from_metadata(raw) if reasoning_opted_in else ()
    default_reasoning_level = (
        _default_reasoning_level_from_metadata(raw, reasoning_levels) if reasoning_opted_in else None
    )
    base_instructions = raw.get("base_instructions")
    return UpstreamModel(
        slug=source_model.model,
        display_name=display_name,
        description=display_name,
        base_instructions=base_instructions if isinstance(base_instructions, str) else "",
        context_window=context_window,
        input_modalities=input_modalities,
        supported_reasoning_levels=reasoning_levels,
        default_reasoning_level=default_reasoning_level,
        supports_reasoning_summaries=reasoning_opted_in and raw.get("supports_reasoning_summaries") is True,
        support_verbosity=False,
        default_verbosity=None,
        prefer_websockets=source.kind in {"openrouter", "claude", "antigravity"},
        supports_parallel_tool_calls=supports_parallel_tools,
        supported_in_api=True,
        minimal_client_version=None,
        priority=0,
        available_in_plans=frozenset(),
        source_kind=source.kind,
        source_id=source.id,
        raw=raw,
    )


def _reasoning_levels_from_metadata(raw: dict[str, JsonValue]) -> tuple[ReasoningLevel, ...]:
    """Reasoning efforts advertised for a source model.

    Source catalogs have no first-class reasoning schema, so operators declare
    the efforts their backend accepts under ``supported_reasoning_levels`` in
    ``raw_metadata_json``. Both shapes are accepted::

        ["low", "high", "max"]
        [{"effort": "low", "description": "Low reasoning effort"}]

    Efforts are normalized (trimmed and lowercased) and deduplicated.
    Validation is on shape, not on membership of a fixed vocabulary: backends
    disagree on which efforts exist (GLM exposes ``none``, Model Studio
    includes it, others stop at ``low``/``high``/``max``), so an enum here
    would silently drop efforts a provider really accepts. Malformed entries --
    a non-string, a mapping without a string ``effort``, an empty slug -- are
    ignored, keeping the previous no-reasoning default for models that never
    opted in.
    """
    declared = raw.get("supported_reasoning_levels")
    if not is_json_list(declared):
        return ()
    levels: list[ReasoningLevel] = []
    seen: set[str] = set()
    for item in declared:
        if isinstance(item, str):
            effort = item
            description = f"{item.strip().lower()} reasoning effort"
        elif is_json_mapping(item):
            effort_value = item.get("effort")
            if not isinstance(effort_value, str):
                continue
            effort = effort_value
            description_value = item.get("description")
            description = (
                description_value
                if isinstance(description_value, str)
                else f"{effort.strip().lower()} reasoning effort"
            )
        else:
            continue
        effort = effort.strip().lower()
        if not effort or effort in seen:
            continue
        seen.add(effort)
        levels.append(ReasoningLevel(effort=effort, description=description))
    return tuple(levels)


def _default_reasoning_level_from_metadata(
    raw: dict[str, JsonValue],
    levels: tuple[ReasoningLevel, ...],
) -> str | None:
    """Operator-declared default effort, restricted to the advertised levels."""
    declared = raw.get("default_reasoning_level")
    if not isinstance(declared, str):
        return None
    normalized = declared.strip().lower()
    if not any(level.effort == normalized for level in levels):
        return None
    return normalized


def _enabled_source_model(source: ModelSource, model: str) -> ModelSourceModel | None:
    return next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )


def source_model_reasoning_levels(source: ModelSource, model: str) -> tuple[ReasoningLevel, ...]:
    """Reasoning efforts an opted-in source model declared.

    Gated on ``supports_reasoning`` like the catalog derivation, so the
    unsupported-effort restore cannot hand a declared effort to a model whose
    operator left the Reasoning switch off.
    """
    entry = _enabled_source_model(source, model)
    if entry is None:
        return ()
    raw = _raw_metadata(entry)
    if raw.get("supports_reasoning") is not True:
        return ()
    return _reasoning_levels_from_metadata(raw)


def source_model_supports_reasoning(source: ModelSource, model: str) -> bool:
    """Whether the operator turned the model's Reasoning switch on.

    ``"supports_reasoning": true`` in ``raw_metadata_json`` is the single
    opt-in, written by the dashboard's Reasoning checkbox. Declared levels do
    not imply it: they describe *which* efforts an opted-in backend accepts,
    not *whether* reasoning is allowed at all, and the catalog derivation is
    gated on this same flag so the two can never disagree. Everything else is
    treated as non-reasoning, so client-sent reasoning toggles are stripped
    before forwarding on the chat path.
    """
    entry = _enabled_source_model(source, model)
    if entry is None:
        return False
    return _raw_metadata(entry).get("supports_reasoning") is True


def source_model_display_name(source: ModelSource, model: str) -> str:
    """The catalog display name of a source model being dispatched."""
    entry = _enabled_source_model(source, model)
    if entry is None:
        raise LookupError(f"Model {model!r} is not enabled on source {source.id}")
    return entry.display_name or entry.model


def source_model_request_overrides(source: ModelSource, model: str) -> dict[str, JsonValue]:
    """Operator-configured request overrides for a source model.

    Overrides live under ``"source_request_overrides"`` in
    ``raw_metadata_json`` and are applied server-side when forwarding; they are
    stripped from the client-visible catalog metadata (see
    ``_to_upstream_model``).
    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None:
        return {}
    value = _raw_metadata(entry).get("source_request_overrides")
    if not is_json_mapping(value):
        return {}
    return dict(value)


def source_model_supported_tool_types(source: ModelSource, model: str) -> frozenset[str]:
    """Non-function Responses tool types the source model declares support for.

    Function tools are always forwarded to OpenAI-compatible sources; hosted
    tool types are dropped unless the model opts in via
    ``"supports_search_tool": true`` (web search) or lists the tool type in
    ``"experimental_supported_tools"`` in ``raw_metadata_json``.
    A declared ``"multi_agent_version"`` also implies support for the
    ``"namespace"`` collaboration tool.

    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None:
        return frozenset()
    raw = _raw_metadata(entry)
    supported: set[str] = set()
    if raw.get("supports_search_tool") is True:
        supported |= _SEARCH_TOOL_TYPES
    experimental = raw.get("experimental_supported_tools")
    if is_json_list(experimental):
        supported.update(item for item in experimental if isinstance(item, str))
    multi_agent_version = raw.get("multi_agent_version")
    if isinstance(multi_agent_version, str) and multi_agent_version.strip():
        supported.add("namespace")

    return frozenset(supported)


def source_model_is_priced(source: ModelSource, model: str, *, include_audio: bool = False) -> bool:
    """Whether settlement can price a request for ``model`` on this source."""
    entry = _enabled_source_model(source, model)
    if entry is None:
        return False
    if source.kind == "openrouter":
        # OpenRouter reports the charge with each response.
        return True
    if source.kind in ("claude", "antigravity", "openai_apikey"):
        # Priced from the global catalog, as in ``source_model_cost_usd``.
        return source_model_cost_usd(source, model, input_tokens=1, output_tokens=1) is not None
    if entry.input_per_1m is not None or entry.cached_input_per_1m is not None or entry.output_per_1m is not None:
        return True
    return include_audio and entry.audio_per_minute is not None


def source_model_cost_usd(
    source: ModelSource,
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    cache_creation_tokens: int | None = None,
    cache_creation_5m_tokens: int | None = None,
    cache_creation_1h_tokens: int | None = None,
) -> float | None:
    """Price usage against the source's per-model rates.

    Returns ``None`` when the source has no catalog entry for the model or
    the entry declares no pricing, so callers can fall back to their default
    cost handling. Mirrors the subscription pricing semantics: cached input
    tokens are billed at the cached rate and subtracted from billable input.
    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None:
        return None
    if source.kind == "claude":
        from app.core.usage.pricing import ClaudeUsageTokens, calculate_claude_cost_breakdown, get_pricing_for_model

        resolved = get_pricing_for_model(model.removeprefix("anthropic/"))
        if resolved is None:
            return None
        breakdown = calculate_claude_cost_breakdown(
            ClaudeUsageTokens(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cached_input_tokens,
                cache_creation_tokens=cache_creation_tokens,
                cache_creation_5m_tokens=cache_creation_5m_tokens,
                cache_creation_1h_tokens=cache_creation_1h_tokens,
            ),
            resolved[1],
        )
        return breakdown.total_usd if breakdown is not None else None
    if source.kind in ("antigravity", "openai_apikey"):
        from app.core.usage.pricing import UsageTokens, calculate_cost_from_usage, get_pricing_for_model
        from app.modules.antigravity.constants import MODEL_PREFIX
        from app.modules.openai_api.schemas import OPENAI_API_MODEL_PREFIX

        # Antigravity: the Gemini API (or Anthropic) list price of the model family, an API-equivalent
        # estimate that keeps the published context tiers. OpenAI API: the price the credit is charged.
        prefix = MODEL_PREFIX if source.kind == "antigravity" else OPENAI_API_MODEL_PREFIX
        resolved = get_pricing_for_model(model.removeprefix(prefix))
        if resolved is None:
            return None
        return calculate_cost_from_usage(
            UsageTokens(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cached_input_tokens,
            ),
            resolved[1],
        )
    input_rate = entry.input_per_1m
    cached_rate = entry.cached_input_per_1m if entry.cached_input_per_1m is not None else input_rate
    output_rate = entry.output_per_1m
    billable_input = max(0, input_tokens - cached_input_tokens)
    if any(
        (
            billable_input and input_rate is None,
            cached_input_tokens and cached_rate is None,
            output_tokens and output_rate is None,
        )
    ):
        return None
    return (
        (billable_input / 1_000_000) * (input_rate or 0)
        + (cached_input_tokens / 1_000_000) * (cached_rate or 0)
        + (output_tokens / 1_000_000) * (output_rate or 0)
    )


def source_model_audio_cost_usd(source: ModelSource, model: str, audio_seconds: float) -> float | None:
    """Price transcribed audio against the source model's per-minute rate.

    Returns ``None`` when the model has no ``audio_per_minute`` rate so the
    caller can fall back to token pricing (or fail closed for limited keys).
    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None or entry.audio_per_minute is None:
        return None
    if audio_seconds <= 0:
        return 0.0
    return (audio_seconds / 60.0) * entry.audio_per_minute


def _raw_metadata(source_model: ModelSourceModel) -> dict[str, JsonValue]:
    if source_model.raw_metadata_json is None:
        return {}
    parsed = json.loads(source_model.raw_metadata_json)
    return parsed if isinstance(parsed, dict) else {}


def source_model_supports_vision(source: ModelSource, model: str) -> bool:
    """Whether the enabled ``ModelSourceModel`` entry for ``model`` declares ``supports_vision`` (#2123 WP-C1)."""

    entry = _enabled_source_model(source, model)
    return entry is not None and bool(entry.supports_vision)
