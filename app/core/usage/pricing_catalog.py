"""Public catalog adapters; only validated OpenAI, Anthropic and Google text-token prices enter accounting.

models.dev also names OpenAI's text models; those names are kept beside the prices for providers whose own model
lists carry none.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import aiohttp

from app.core.types import JsonValue
from app.core.usage.pricing import DEFAULT_PRICING_MODELS, ModelPrice

logger = logging.getLogger(__name__)
MODELS_DEV_URL = "https://models.dev/api.json"
LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
BUNDLE_PATH = Path(__file__).with_name("pricing_snapshot.json")
_FIELDS = {field.name for field in fields(ModelPrice)}
MAX_CATALOG_BYTES = 16 * 1024 * 1024
# Google's Gemini API list prices; LiteLLM namespaces them as `gemini/<model>`.
_LITELLM_PROVIDERS = {"openai": "", "anthropic": "", "gemini": "gemini/"}
# Service tiers the catalogs publish separate token prices for.
_SERVICE_TIERS = ("priority", "flex", "ultrafast")


def _object(value: JsonValue) -> dict[str, JsonValue]:
    return value if isinstance(value, dict) else {}


def _rates(data: dict[str, JsonValue], names: dict[str, str], scale: float = 1.0) -> dict[str, float]:
    result: dict[str, float] = {}
    for source, target in names.items():
        value = data.get(source)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid price field: {source}")
        scaled = float(Decimal(str(value)) * Decimal(str(scale)))
        if not math.isfinite(scaled):
            raise ValueError(f"Invalid scaled price: {source}")
        result[target] = scaled
    return result


def _price(values: dict[str, float]) -> ModelPrice:
    if not {"input_per_1m", "output_per_1m"} <= values.keys():
        raise ValueError("Incomplete base prices")
    for prefix in (
        "priority_",
        "flex_",
        "ultrafast_",
        "long_context_",
        "priority_long_context_",
        "flex_long_context_",
        "ultrafast_long_context_",
    ):
        group = {prefix + part + "_per_1m" for part in ("input", "output")}
        present = (group | {prefix + "cached_input_per_1m", prefix + "cache_write_input_per_1m"}) & values.keys()
        if present and not group <= values.keys():
            raise ValueError("Incomplete tier prices")
        if present and "long_context_" in prefix and values.get("long_context_threshold_tokens", 0) <= 0:
            raise ValueError("Missing context threshold")
    return ModelPrice(**values)


def parse_models_dev(payload: JsonValue) -> dict[str, ModelPrice]:
    result: dict[str, ModelPrice] = {}
    base_names = {"input": "input_per_1m", "output": "output_per_1m", "cache_read": "cached_input_per_1m"}
    for provider in ("openai", "anthropic", "google"):
        # Anthropic cache writes carry a TTL and are mapped to the 5m/1h fields below;
        # Google bills cache storage per hour, not per written token.
        names = base_names if provider != "openai" else {**base_names, "cache_write": "cache_write_input_per_1m"}
        models = _object(_object(_object(payload).get(provider)).get("models"))
        for model, raw in models.items():
            entry = _object(raw)
            # The bare personality alias must keep resolving to the canonical Sol entry.
            if model == "gpt-5.6" or _object(entry.get("modalities")).get("output") != ["text"]:
                continue
            try:
                cost = _object(entry.get("cost"))
                values = _rates(cost, names)
                if provider == "anthropic":
                    values.update(
                        _rates(
                            cost,
                            {
                                "cache_write": "cache_write_5m_per_1m",
                                "cache_write_5m": "cache_write_5m_per_1m",
                                "cache_write_1h": "cache_write_1h_per_1m",
                            },
                        )
                    )
                tiers = cost.get("tiers", [])
                if not isinstance(tiers, list) or len(tiers) > 1:
                    raise ValueError("Unsupported context tiers")
                if tiers:
                    tier = _object(tiers[0])
                    descriptor = _object(tier.get("tier"))
                    if descriptor.get("type") != "context":
                        raise ValueError("Unsupported price tier")
                    values.update(_rates(descriptor, {"size": "long_context_threshold_tokens"}))
                    values.update(_rates(tier, {key: "long_context_" + value for key, value in names.items()}))
                    if provider == "anthropic":
                        values.update(
                            _rates(
                                tier,
                                {
                                    "cache_write_5m": "long_context_cache_write_5m_per_1m",
                                    "cache_write_1h": "long_context_cache_write_1h_per_1m",
                                },
                            )
                        )
                elif cost.get("context_over_200k") is not None:
                    # Legacy data has no precise threshold. Do not guess 200k vs 272k.
                    raise ValueError("Context tier lacks an explicit threshold")
                modes = _object(_object(entry.get("experimental")).get("modes")) if provider == "openai" else {}
                for raw_mode in modes.values():
                    mode = _object(raw_mode)
                    tier_name = _object(_object(mode.get("provider")).get("body")).get("service_tier")
                    if tier_name in _SERVICE_TIERS:
                        mode_cost = _object(mode.get("cost"))
                        mode_values = _rates(mode_cost, {k: f"{tier_name}_{v}" for k, v in names.items()})
                        if tier_name == "ultrafast":
                            try:
                                mode_values.update(_ultrafast_context_tier_rates(mode_cost, values, mode_values, names))
                            except (ValueError, OverflowError):
                                logger.debug("Ignoring unsupported ultrafast context tiers for %s", model)
                                continue
                        values.update(mode_values)
                result[model.lower()] = _price(values)
            except (ValueError, OverflowError):
                logger.debug("Ignoring unsupported models.dev price for %s", model)
    if not result:
        raise ValueError("models.dev supplied no valid OpenAI prices")
    return result


def _ultrafast_context_tier_rates(
    mode_cost: dict[str, JsonValue],
    base_values: dict[str, float],
    mode_values: dict[str, float],
    names: dict[str, str],
) -> dict[str, float]:
    """Ultrafast long-context prices; their threshold must equal the model's base context threshold."""
    mode_tiers = mode_cost.get("tiers", [])
    if not isinstance(mode_tiers, list) or len(mode_tiers) > 1:
        raise ValueError("Unsupported mode context tiers")
    if not mode_tiers:
        return {}
    mode_tier = _object(mode_tiers[0])
    descriptor = _object(mode_tier.get("tier"))
    threshold = base_values.get("long_context_threshold_tokens")
    if (
        descriptor.get("type") != "context"
        or threshold is None
        or threshold <= 0
        or descriptor.get("size") != threshold
    ):
        raise ValueError("Mode context threshold differs from base")
    tier_values = _rates(mode_tier, {k: f"ultrafast_long_context_{v}" for k, v in names.items()})
    if not {"ultrafast_long_context_input_per_1m", "ultrafast_long_context_output_per_1m"} <= tier_values.keys():
        raise ValueError("Incomplete mode context tier prices")
    _price({**base_values, **mode_values, **tier_values})
    return tier_values


def parse_models_dev_names(payload: JsonValue) -> dict[str, str]:
    """OpenAI's text-model names as published in models.dev's OpenAI section."""
    models = _object(_object(_object(payload).get("openai")).get("models"))
    result: dict[str, str] = {}
    for model, raw in models.items():
        entry = _object(raw)
        name = entry.get("name")
        if _object(entry.get("modalities")).get("output") == ["text"] and isinstance(name, str) and name.strip():
            result[model.lower()] = name.strip()
    return result


def parse_litellm(payload: JsonValue) -> dict[str, ModelPrice]:
    result: dict[str, ModelPrice] = {}
    shared_base = {
        "input_cost_per_token": "input_per_1m",
        "output_cost_per_token": "output_per_1m",
        "cache_read_input_token_cost": "cached_input_per_1m",
    }
    for model, raw in _object(payload).items():
        entry = _object(raw)
        provider = entry.get("litellm_provider")
        if not isinstance(provider, str) or provider not in _LITELLM_PROVIDERS or entry.get("mode") != "chat":
            continue
        namespace = _LITELLM_PROVIDERS[provider]
        if not model.startswith(namespace) or "/" in model.removeprefix(namespace):
            continue
        model = model.removeprefix(namespace)
        if any(word in model for word in ("audio", "realtime")) or model == "gpt-5.6":
            continue
        # Anthropic cache writes carry a TTL and are mapped to the 5m/1h fields below.
        base = (
            shared_base
            if provider != "openai"
            else {**shared_base, "cache_creation_input_token_cost": "cache_write_input_per_1m"}
        )
        try:
            values = _rates(entry, base, 1_000_000)
            if provider == "anthropic":
                values.update(
                    _rates(
                        entry,
                        {
                            "cache_creation_input_token_cost": "cache_write_5m_per_1m",
                            "cache_creation_input_token_cost_above_1hr": "cache_write_1h_per_1m",
                        },
                        1_000_000,
                    )
                )
            for tier in _SERVICE_TIERS:
                values.update(_rates(entry, {f"{k}_{tier}": f"{tier}_{v}" for k, v in base.items()}, 1_000_000))
            thresholds = {
                int(key.split("_above_")[1].split("k_tokens")[0]) * 1000
                for key in entry
                if key.startswith("input_cost_per_token_above_") and "k_tokens" in key
            }
            if len(thresholds) > 1:
                raise ValueError("Unsupported multiple thresholds")
            if thresholds:
                threshold = thresholds.pop()
                values["long_context_threshold_tokens"] = float(threshold)
                for tier in ("", *_SERVICE_TIERS):
                    suffix = f"_above_{threshold // 1000}k_tokens" + (f"_{tier}" if tier else "")
                    prefix = f"{tier}_long_context_" if tier else "long_context_"
                    values.update(_rates(entry, {k + suffix: prefix + v for k, v in base.items()}, 1_000_000))
                if provider == "anthropic":
                    long_5m = f"cache_creation_input_token_cost_above_{threshold // 1000}k_tokens"
                    long_1h = f"cache_creation_input_token_cost_above_1hr_above_{threshold // 1000}k_tokens"
                    values.update(
                        _rates(
                            entry,
                            {
                                long_5m: "long_context_cache_write_5m_per_1m",
                                long_1h: "long_context_cache_write_1h_per_1m",
                            },
                            1_000_000,
                        )
                    )
            result[model.lower()] = _price(values)
        except (ValueError, OverflowError):
            logger.debug("Ignoring unsupported LiteLLM price for %s", model)
    if not result:
        raise ValueError("LiteLLM supplied no valid OpenAI prices")
    return result


def merge_catalogs(primary: dict[str, ModelPrice], secondary: dict[str, ModelPrice]) -> dict[str, ModelPrice]:
    result = dict(secondary)
    for model, price in primary.items():
        other = secondary.get(model)
        values = asdict(price)
        if (
            other is not None
            and all(
                a is not None and b is not None and math.isclose(a, b, rel_tol=1e-6)
                for a, b in (
                    (price.input_per_1m, other.input_per_1m),
                    (price.output_per_1m, other.output_per_1m),
                    (price.cached_input_per_1m, other.cached_input_per_1m),
                )
            )
            and price.long_context_threshold_tokens == other.long_context_threshold_tokens
            and all(
                value is None or asdict(other)[key] is None or math.isclose(value, asdict(other)[key], rel_tol=1e-6)
                for key, value in values.items()
            )
        ):
            values = {key: value if value is not None else asdict(other)[key] for key, value in values.items()}
        result[model] = ModelPrice(**values)
    return result


def snapshot_updated_at(payload: JsonValue) -> datetime:
    value = _object(payload).get("updated_at", "1970-01-01T00:00:00+00:00")
    if not isinstance(value, str):
        raise ValueError("Invalid pricing snapshot timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Pricing snapshot timestamp must include timezone")
    return parsed


def decode_snapshot(payload: JsonValue) -> dict[str, ModelPrice]:
    root = _object(payload)
    snapshot_updated_at(payload)
    if root.get("schema_version") != 1:
        raise ValueError("Unsupported pricing snapshot")
    result = {
        model: _price(_rates(_object(raw), {key: key for key in _FIELDS}))
        for model, raw in _object(root.get("models")).items()
    }
    if not result:
        raise ValueError("Empty pricing snapshot")
    return result


def decode_snapshot_names(payload: JsonValue) -> dict[str, str]:
    result: dict[str, str] = {}
    for model, name in _object(_object(payload).get("names")).items():
        if not isinstance(name, str):
            raise ValueError("Invalid model name in pricing snapshot")
        result[model] = name
    return result


def encode_snapshot(prices: dict[str, ModelPrice], names: dict[str, str] | None = None) -> str:
    return (
        json.dumps(
            {
                "schema_version": 1,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "sources": [MODELS_DEV_URL, LITELLM_URL],
                "models": {
                    model: {k: v for k, v in asdict(price).items() if v is not None}
                    for model, price in sorted(prices.items())
                },
                "names": dict(sorted((names or {}).items())),
            },
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )


@dataclass(frozen=True)
class PublicCatalog:
    prices: dict[str, ModelPrice]
    names: dict[str, str]


async def fetch_catalogs() -> PublicCatalog:
    catalogs: list[dict[str, ModelPrice]] = []
    names: dict[str, str] = {}
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=20),
        trust_env=True,
        headers={"User-Agent": "codex-lb", "Accept": "application/json"},
    ) as session:
        for url, parser in ((MODELS_DEV_URL, parse_models_dev), (LITELLM_URL, parse_litellm)):
            try:
                async with session.get(url) as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        body.extend(chunk)
                        if len(body) > MAX_CATALOG_BYTES:
                            raise ValueError("Pricing response too large")
                    payload = json.loads(body)
                    catalogs.append(parser(payload))
                    if url == MODELS_DEV_URL:
                        names = parse_models_dev_names(payload)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                logger.warning("Pricing source unavailable: %s", url, exc_info=True)
                catalogs.append({})
    if not any(catalogs):
        raise ValueError("All pricing sources failed")
    return PublicCatalog(merge_catalogs(catalogs[0], catalogs[1]), names)


_prices: dict[str, ModelPrice] | None = None
_names: dict[str, str] | None = None


def get_active_prices() -> dict[str, ModelPrice]:
    global _prices
    if _prices is None:
        _prices = merge_catalogs(decode_snapshot(json.loads(BUNDLE_PATH.read_text())), DEFAULT_PRICING_MODELS)
    return _prices


def install_prices(prices: dict[str, ModelPrice]) -> None:
    global _prices
    _prices = merge_catalogs(prices, get_active_prices())


def get_active_model_names() -> dict[str, str]:
    global _names
    if _names is None:
        _names = decode_snapshot_names(json.loads(BUNDLE_PATH.read_text()))
    return _names


def install_model_names(names: dict[str, str]) -> None:
    """Newer names win; a model models.dev stops listing keeps its last name."""
    global _names
    _names = {**get_active_model_names(), **names}
