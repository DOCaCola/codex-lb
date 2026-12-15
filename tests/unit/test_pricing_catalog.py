from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.core.usage import pricing_catalog as catalog
from app.core.usage.pricing import (
    ModelPrice,
    UsageTokens,
    calculate_cost_from_usage,
    calculate_cost_microdollars_from_usage,
    get_pricing_for_model,
)


@pytest.fixture(autouse=True)
def isolated_catalog(monkeypatch):
    monkeypatch.setattr(catalog, "_prices", None)


def models_dev(cost=None):
    return {
        "openai": {
            "models": {
                "gpt-test": {
                    "modalities": {"output": ["text"]},
                    "cost": cost or {"input": 10, "output": 50, "cache_read": 1},
                }
            }
        }
    }


@pytest.mark.parametrize("source", ["models_dev", "litellm"])
def test_ultrafast_prices_survive_catalog_snapshot_roundtrip(source):
    if source == "models_dev":
        data = models_dev(
            {
                "input": 10,
                "output": 50,
                "cache_read": 1,
                "tiers": [{"tier": {"type": "context", "size": 272000}, "input": 20, "output": 75}],
            }
        )
        data["openai"]["models"]["gpt-test"]["experimental"] = {
            "modes": {
                "ultrafast": {
                    "provider": {"body": {"service_tier": "ultrafast"}},
                    "cost": {
                        "input": 60,
                        "output": 300,
                        "cache_read": 6,
                        "tiers": [
                            {"tier": {"type": "context", "size": 272000}, "input": 120, "output": 450, "cache_read": 12}
                        ],
                    },
                }
            }
        }
        prices = catalog.parse_models_dev(data)
    else:
        prices = catalog.parse_litellm(
            {
                "gpt-test": {
                    "litellm_provider": "openai",
                    "mode": "chat",
                    "input_cost_per_token": 0.00001,
                    "output_cost_per_token": 0.00005,
                    "cache_read_input_token_cost": 0.000001,
                    "input_cost_per_token_above_272k_tokens": 0.00002,
                    "output_cost_per_token_above_272k_tokens": 0.000075,
                    "input_cost_per_token_ultrafast": 0.00006,
                    "output_cost_per_token_ultrafast": 0.0003,
                    "cache_read_input_token_cost_ultrafast": 0.000006,
                    "input_cost_per_token_above_272k_tokens_ultrafast": 0.00012,
                    "output_cost_per_token_above_272k_tokens_ultrafast": 0.00045,
                    "cache_read_input_token_cost_above_272k_tokens_ultrafast": 0.000012,
                }
            }
        )
    restored = catalog.decode_snapshot(json.loads(catalog.encode_snapshot(prices)))
    assert restored == prices
    price = restored["gpt-test"]
    assert calculate_cost_from_usage(UsageTokens(100000, 10000, 20000), price, service_tier="ultrafast") == (
        pytest.approx(7.92)
    )
    assert calculate_cost_from_usage(UsageTokens(300000, 10000, 50000), price, service_tier="ultrafast") == (
        pytest.approx(35.1)
    )


@pytest.mark.parametrize("source", ["models_dev", "litellm"])
@pytest.mark.parametrize("input_price", [None, -1, float("nan"), float("inf"), True])
def test_invalid_ultrafast_prices_do_not_enter_catalog(source, input_price):
    if source == "models_dev":
        data = models_dev()
        data["openai"]["models"]["gpt-test"]["experimental"] = {
            "modes": {
                "ultrafast": {
                    "provider": {"body": {"service_tier": "ultrafast"}},
                    "cost": {"input": input_price, "output": 300},
                }
            }
        }
        parser = catalog.parse_models_dev
    else:
        data = {
            "gpt-test": {
                "litellm_provider": "openai",
                "mode": "chat",
                "input_cost_per_token": 0.00001,
                "output_cost_per_token": 0.00005,
                "input_cost_per_token_ultrafast": input_price,
                "output_cost_per_token_ultrafast": 0.0003,
            }
        }
        parser = catalog.parse_litellm
    with pytest.raises(ValueError):
        parser(data)


def test_compatible_refresh_retains_bundled_ultrafast_prices():
    bundled = catalog.get_active_prices()["gpt-6-astra"]
    catalog.install_prices({"gpt-6-astra": ModelPrice(10, 50, 1, long_context_threshold_tokens=272000)})

    price = catalog.get_active_prices()["gpt-6-astra"]
    assert price == bundled
    assert calculate_cost_from_usage(UsageTokens(100000, 10000), price, service_tier="ultrafast") == 9.0
    assert calculate_cost_from_usage(UsageTokens(272001, 10000, 20000), price, service_tier="ultrafast") == (
        pytest.approx(34.98012)
    )


@pytest.mark.parametrize(
    "tiers",
    [
        "invalid",
        [{"tier": {"type": "context", "size": 300000}, "input": 120, "output": 450}],
        [{"tier": {"type": "other", "size": 272000}, "input": 120, "output": 450}],
        [{"tier": {"type": "context", "size": 272000}, "input": 120}],
        [
            {"tier": {"type": "context", "size": 272000}, "input": 120, "output": 450},
            {"tier": {"type": "context", "size": 300000}, "input": 120, "output": 450},
        ],
    ],
)
def test_invalid_ultrafast_mode_context_tiers_are_rejected(tiers):
    data = models_dev(
        {"input": 10, "output": 50, "tiers": [{"tier": {"type": "context", "size": 272000}, "input": 20, "output": 75}]}
    )
    data["openai"]["models"]["gpt-test"]["experimental"] = {
        "modes": {
            "ultrafast": {
                "provider": {"body": {"service_tier": "ultrafast"}},
                "cost": {"input": 60, "output": 300, "tiers": tiers},
            }
        }
    }

    price = catalog.parse_models_dev(data)["gpt-test"]
    assert price == ModelPrice(
        10,
        50,
        long_context_threshold_tokens=272000,
        long_context_input_per_1m=20,
        long_context_output_per_1m=75,
    )


def test_invalid_ultrafast_context_tier_without_base_tiers_keeps_standard_prices():
    data = models_dev({"input": 10, "output": 50, "cache_read": 1})
    data["openai"]["models"]["gpt-test"]["experimental"] = {
        "modes": {
            "ultrafast": {
                "provider": {"body": {"service_tier": "ultrafast"}},
                "cost": {
                    "input": 60,
                    "output": 300,
                    "tiers": [{"tier": {"type": "context", "size": 272000}, "input": 120, "output": 450}],
                },
            }
        }
    }

    price = catalog.parse_models_dev(data)["gpt-test"]
    assert price == ModelPrice(10, 50, 1)


def test_models_dev_units_context_threshold_and_priority():
    data = models_dev(
        {
            "input": 10,
            "output": 50,
            "cache_read": 1,
            "tiers": [{"tier": {"type": "context", "size": 272000}, "input": 20, "output": 75, "cache_read": 2}],
        }
    )
    data["openai"]["models"]["gpt-test"]["experimental"] = {
        "modes": {
            "fast": {
                "cost": {"input": 20, "output": 100, "cache_read": 2},
                "provider": {"body": {"service_tier": "priority"}},
            }
        }
    }
    price = catalog.parse_models_dev(data)["gpt-test"]
    assert price.long_context_threshold_tokens == 272000
    assert price.priority_output_per_1m == 100
    assert calculate_cost_from_usage(UsageTokens(300000, 1000, 100000), price) == 4.275


def test_models_dev_anthropic_cache_write_tiers():
    payload = {
        **models_dev(),
        "anthropic": {
            "models": {
                "claude-test": {
                    "modalities": {"output": ["text"]},
                    "cost": {"input": 1, "output": 5, "cache_read": 0.1, "cache_write_5m": 1.25, "cache_write_1h": 2},
                }
            }
        },
    }
    price = catalog.parse_models_dev(payload)["claude-test"]
    assert price.cache_write_5m_per_1m == 1.25
    assert price.cache_write_1h_per_1m == 2


def test_litellm_anthropic_actual_cache_write_fields_and_context_tier():
    entry = {
        "litellm_provider": "anthropic",
        "mode": "chat",
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 5e-6,
        "cache_read_input_token_cost": 1e-7,
        "cache_creation_input_token_cost": 1.25e-6,
        "cache_creation_input_token_cost_above_1hr": 2e-6,
        "input_cost_per_token_above_200k_tokens": 2e-6,
        "output_cost_per_token_above_200k_tokens": 1e-5,
        "cache_read_input_token_cost_above_200k_tokens": 2e-7,
        "cache_creation_input_token_cost_above_200k_tokens": 2.5e-6,
        "cache_creation_input_token_cost_above_1hr_above_200k_tokens": 4e-6,
    }
    price = catalog.parse_litellm({"claude-haiku-4-5": entry})["claude-haiku-4-5"]
    assert price.cache_write_1h_per_1m == 2
    assert price.long_context_cache_write_5m_per_1m == 2.5
    assert price.long_context_cache_write_1h_per_1m == 4
    assert price.long_context_threshold_tokens == 200_000
    zero = catalog.parse_litellm({"claude-free": {**entry, "cache_creation_input_token_cost_above_1hr": 0}})[
        "claude-free"
    ]
    assert zero.cache_write_1h_per_1m == 0
    missing = catalog.parse_litellm(
        {
            "claude-missing": {
                key: value for key, value in entry.items() if key != "cache_creation_input_token_cost_above_1hr"
            }
        }
    )["claude-missing"]
    assert missing.cache_write_1h_per_1m is None


@pytest.mark.parametrize("source", ["models_dev", "litellm"])
def test_cache_write_prices_survive_catalog_snapshot_roundtrip(source):
    if source == "models_dev":
        prices = catalog.parse_models_dev(models_dev({"input": 10, "output": 50, "cache_read": 1, "cache_write": 12.5}))
    else:
        prices = catalog.parse_litellm(
            {
                "gpt-test": {
                    "litellm_provider": "openai",
                    "mode": "chat",
                    "input_cost_per_token": 1e-5,
                    "output_cost_per_token": 5e-5,
                    "cache_read_input_token_cost": 1e-6,
                    "cache_creation_input_token_cost": 1.25e-5,
                }
            }
        )
    restored = catalog.decode_snapshot(json.loads(catalog.encode_snapshot(prices)))
    usage = UsageTokens(100_000, 1000, 20_000, 50_000)
    assert calculate_cost_from_usage(usage, restored["gpt-test"]) == pytest.approx(0.995)


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), True, "12.5"])
def test_invalid_cache_write_price_rejects_catalog(bad):
    with pytest.raises(ValueError):
        catalog.parse_models_dev(models_dev({"input": 10, "output": 50, "cache_write": bad}))


def test_conflicting_write_price_does_not_mix_tier_groups():
    primary = ModelPrice(10, 50, 1, cache_write_input_per_1m=12.5)
    secondary = replace(primary, cache_write_input_per_1m=15, priority_input_per_1m=20, priority_output_per_1m=100)
    merged = catalog.merge_catalogs({"gpt-test": primary}, {"gpt-test": secondary})["gpt-test"]
    usage = UsageTokens(100_000, 0, cache_write_input_tokens=100_000)
    assert calculate_cost_from_usage(usage, merged, service_tier="priority") == pytest.approx(1.25)


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), True, "10"])
def test_invalid_source_cannot_install_prices(bad):
    with pytest.raises(ValueError):
        catalog.parse_models_dev(models_dev({"input": bad, "output": 50}))


@pytest.mark.parametrize("source", ["models_dev", "litellm"])
def test_openai_cache_write_prices_survive_catalog_snapshot_roundtrip(source):
    if source == "models_dev":
        data = models_dev(
            {
                "input": 10,
                "output": 50,
                "cache_read": 1,
                "cache_write": 12.5,
                "tiers": [
                    {
                        "tier": {"type": "context", "size": 272000},
                        "input": 20,
                        "output": 75,
                        "cache_read": 2,
                        "cache_write": 25,
                    }
                ],
            }
        )
        prices = catalog.parse_models_dev(data)
    else:
        prices = catalog.parse_litellm(
            {
                "gpt-test": {
                    "litellm_provider": "openai",
                    "mode": "chat",
                    "input_cost_per_token": 1e-5,
                    "output_cost_per_token": 5e-5,
                    "cache_read_input_token_cost": 1e-6,
                    "cache_creation_input_token_cost": 1.25e-5,
                    "input_cost_per_token_above_272k_tokens": 2e-5,
                    "output_cost_per_token_above_272k_tokens": 7.5e-5,
                    "cache_creation_input_token_cost_above_272k_tokens": 2.5e-5,
                }
            }
        )
    restored = catalog.decode_snapshot(json.loads(catalog.encode_snapshot(prices)))["gpt-test"]
    assert restored.cache_write_input_per_1m == pytest.approx(12.5)
    assert restored.long_context_cache_write_input_per_1m == pytest.approx(25)
    usage = UsageTokens(100_000, 1000, 20_000, 50_000)
    assert calculate_cost_from_usage(usage, restored) == pytest.approx(0.995)


def test_litellm_priority_and_flex_cache_write_prices():
    price = catalog.parse_litellm(
        {
            "gpt-test": {
                "litellm_provider": "openai",
                "mode": "chat",
                "input_cost_per_token": 1e-5,
                "output_cost_per_token": 5e-5,
                "cache_creation_input_token_cost": 1.25e-5,
                "input_cost_per_token_priority": 2e-5,
                "output_cost_per_token_priority": 1e-4,
                "cache_creation_input_token_cost_priority": 2.5e-5,
                "input_cost_per_token_flex": 5e-6,
                "output_cost_per_token_flex": 2.5e-5,
                "cache_creation_input_token_cost_flex": 6.25e-6,
            }
        }
    )["gpt-test"]
    assert price.priority_cache_write_input_per_1m == pytest.approx(25)
    assert price.flex_cache_write_input_per_1m == pytest.approx(6.25)


def test_litellm_ultrafast_prices_include_long_context():
    price = catalog.parse_litellm(
        {
            "gpt-test": {
                "litellm_provider": "openai",
                "mode": "chat",
                "input_cost_per_token": 2e-6,
                "output_cost_per_token": 1e-5,
                "cache_read_input_token_cost": 2e-7,
                "cache_creation_input_token_cost": 2.5e-6,
                "input_cost_per_token_ultrafast": 6e-6,
                "output_cost_per_token_ultrafast": 3e-5,
                "cache_read_input_token_cost_ultrafast": 6e-7,
                "cache_creation_input_token_cost_ultrafast": 7.5e-6,
                "input_cost_per_token_above_272k_tokens": 4e-6,
                "output_cost_per_token_above_272k_tokens": 1.5e-5,
                "input_cost_per_token_above_272k_tokens_ultrafast": 1.2e-5,
                "output_cost_per_token_above_272k_tokens_ultrafast": 4.5e-5,
                "cache_read_input_token_cost_above_272k_tokens_ultrafast": 1.2e-6,
            }
        }
    )["gpt-test"]
    assert price.ultrafast_input_per_1m == pytest.approx(6)
    assert price.ultrafast_output_per_1m == pytest.approx(30)
    assert price.ultrafast_cached_input_per_1m == pytest.approx(0.6)
    assert price.ultrafast_cache_write_input_per_1m == pytest.approx(7.5)
    assert price.ultrafast_long_context_input_per_1m == pytest.approx(12)
    assert price.ultrafast_long_context_output_per_1m == pytest.approx(45)
    assert price.ultrafast_long_context_cached_input_per_1m == pytest.approx(1.2)


def test_models_dev_ultrafast_mode_and_litellm_supplement():
    data = models_dev({"input": 2, "output": 10, "cache_read": 0.2})
    data["openai"]["models"]["gpt-test"]["experimental"] = {
        "modes": {
            "ultrafast": {
                "cost": {"input": 12, "output": 60, "cache_read": 1.2},
                "provider": {"body": {"service_tier": "ultrafast"}},
            }
        }
    }
    assert catalog.parse_models_dev(data)["gpt-test"].ultrafast_output_per_1m == 60
    # A models.dev mode without a published cost leaves the rates to LiteLLM.
    primary = ModelPrice(2, 10, 0.2)
    secondary = replace(primary, ultrafast_input_per_1m=6, ultrafast_output_per_1m=30)
    assert catalog.merge_catalogs({"m": primary}, {"m": secondary})["m"] == secondary


def test_incomplete_ultrafast_prices_reject_model():
    with pytest.raises(ValueError):
        catalog.decode_snapshot(
            {
                "schema_version": 1,
                "updated_at": "2026-12-01T00:00:00+00:00",
                "models": {"m": {"input_per_1m": 2, "output_per_1m": 10, "ultrafast_input_per_1m": 6}},
            }
        )


_ULTRAFAST_PRICE = ModelPrice(
    2,
    10,
    0.2,
    long_context_threshold_tokens=272000,
    long_context_input_per_1m=4,
    long_context_output_per_1m=15,
    long_context_cached_input_per_1m=0.4,
    ultrafast_input_per_1m=6,
    ultrafast_output_per_1m=30,
    ultrafast_cached_input_per_1m=0.6,
    ultrafast_long_context_input_per_1m=12,
    ultrafast_long_context_output_per_1m=45,
    ultrafast_long_context_cached_input_per_1m=1.2,
)


@pytest.mark.parametrize(
    "usage, expected",
    [(UsageTokens(100000, 1000, 80000), 0.198), (UsageTokens(300000, 1000, 100000), 2.565)],
)
def test_ultrafast_bills_its_own_rates(usage, expected):
    assert calculate_cost_from_usage(usage, _ULTRAFAST_PRICE, service_tier="ultrafast") == pytest.approx(expected)


def test_ultrafast_without_published_rates_stays_unpriced():
    assert calculate_cost_from_usage(UsageTokens(1000, 10), ModelPrice(2, 10), service_tier="ultrafast") is None
    base_only = replace(
        _ULTRAFAST_PRICE,
        ultrafast_long_context_input_per_1m=None,
        ultrafast_long_context_output_per_1m=None,
        ultrafast_long_context_cached_input_per_1m=None,
    )
    assert calculate_cost_from_usage(UsageTokens(1000, 10), base_only, service_tier="ultrafast") is not None
    assert calculate_cost_from_usage(UsageTokens(300000, 10), base_only, service_tier="ultrafast") is None


def test_anthropic_cache_write_prices_keep_ttl_fields():
    data = {
        "anthropic": {
            "models": {
                "claude-test": {
                    "modalities": {"output": ["text"]},
                    "cost": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75},
                }
            }
        }
    }
    price = catalog.parse_models_dev(data)["claude-test"]
    assert price.cache_write_5m_per_1m == pytest.approx(3.75)
    assert price.cache_write_input_per_1m is None
    litellm = catalog.parse_litellm(
        {
            "claude-test": {
                "litellm_provider": "anthropic",
                "mode": "chat",
                "input_cost_per_token": 3e-6,
                "output_cost_per_token": 1.5e-5,
                "cache_creation_input_token_cost": 3.75e-6,
            }
        }
    )["claude-test"]
    assert litellm.cache_write_5m_per_1m == pytest.approx(3.75)
    assert litellm.cache_write_input_per_1m is None


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), True, "12.5"])
def test_invalid_cache_write_price_rejects_model(bad):
    with pytest.raises(ValueError):
        catalog.parse_models_dev(models_dev({"input": 10, "output": 50, "cache_write": bad}))


def test_litellm_units_and_non_openai_filter():
    entry = {
        "litellm_provider": "openai",
        "mode": "chat",
        "input_cost_per_token": 1e-5,
        "output_cost_per_token": 5e-5,
        "cache_read_input_token_cost": 1e-6,
        "input_cost_per_token_priority": 2e-5,
        "output_cost_per_token_priority": 1e-4,
    }
    prices = catalog.parse_litellm(
        {"gpt-test": entry, "azure/gpt-test": entry, "foreign": {**entry, "litellm_provider": "bedrock"}}
    )
    assert set(prices) == {"gpt-test"}
    assert prices["gpt-test"].input_per_1m == 10
    assert prices["gpt-test"].priority_output_per_1m == 100


@pytest.mark.parametrize("source_rate, expected", [(0.0000002, 20), (0.000000009999999999999999, 0)])
@pytest.mark.parametrize("tier", [None, "ultrafast"])
def test_litellm_rates_settle_integral_and_fractional_microdollars(source_rate, expected, tier):
    price = catalog.parse_litellm(
        {
            "gpt-test": {
                "litellm_provider": "openai",
                "mode": "chat",
                "input_cost_per_token": source_rate,
                "output_cost_per_token": 0,
                "input_cost_per_token_ultrafast": source_rate,
                "output_cost_per_token_ultrafast": 0,
            }
        }
    )["gpt-test"]

    assert calculate_cost_microdollars_from_usage(UsageTokens(100, 0), price, service_tier=tier) == expected


def test_supplement_only_when_base_prices_agree():
    primary = ModelPrice(10, 50, 1)
    secondary = replace(primary, flex_input_per_1m=5, flex_output_per_1m=25)
    assert catalog.merge_catalogs({"m": primary}, {"m": secondary})["m"] == secondary
    changed = replace(primary, input_per_1m=12)
    assert catalog.merge_catalogs({"m": changed}, {"m": secondary})["m"] == changed


@pytest.mark.parametrize("tier, expected", [(None, 4.275), ("priority", 8.55), ("fast", 8.55), ("flex", 2.1375)])
def test_astra_prices_include_long_context_tiers(tier, expected):
    catalog.install_prices(
        {
            "gpt-6-astra": ModelPrice(
                10,
                50,
                1,
                long_context_threshold_tokens=272000,
                long_context_input_per_1m=20,
                long_context_output_per_1m=75,
                long_context_cached_input_per_1m=2,
                priority_input_per_1m=20,
                priority_output_per_1m=100,
                priority_cached_input_per_1m=2,
                priority_long_context_input_per_1m=40,
                priority_long_context_output_per_1m=150,
                priority_long_context_cached_input_per_1m=4,
                flex_input_per_1m=5,
                flex_output_per_1m=25,
                flex_cached_input_per_1m=0.5,
                flex_long_context_input_per_1m=10,
                flex_long_context_output_per_1m=37.5,
                flex_long_context_cached_input_per_1m=1,
            )
        }
    )
    resolved = get_pricing_for_model("gpt-6-astra-2026-09-04")
    assert resolved is not None
    assert resolved[0] == "gpt-6-astra"
    assert calculate_cost_from_usage(UsageTokens(300000, 1000, 100000), resolved[1], service_tier=tier) == expected


def test_new_dated_model_beats_legacy_gpt5_wildcard():
    catalog.install_prices({"gpt-5.99": ModelPrice(17, 80)})
    assert get_pricing_for_model("gpt-5.99-2026-09-10") == ("gpt-5.99", ModelPrice(17, 80))
    sol = get_pricing_for_model("gpt-5.6")
    assert sol is not None
    assert sol[0] == "gpt-5.6-sol"


def test_snapshot_round_trip_and_partial_refresh_preserves_missing_models():
    prices = catalog.decode_snapshot(json.loads(catalog.BUNDLE_PATH.read_text()))
    assert catalog.decode_snapshot(json.loads(catalog.encode_snapshot(prices))) == prices
    catalog.install_prices({"gpt-test": ModelPrice(1, 2)})
    catalog.install_prices({"gpt-other": ModelPrice(2, 3)})
    assert get_pricing_for_model("gpt-test") == ("gpt-test", ModelPrice(1, 2))


def test_unlisted_gpt5_family_stays_missing_until_pricing_arrives():
    assert get_pricing_for_model("gpt-5.99") is None
    catalog.install_prices({"gpt-5.99": ModelPrice(17, 80)})
    assert get_pricing_for_model("gpt-5.99") == ("gpt-5.99", ModelPrice(17, 80))


def test_partial_source_outage_retains_compatible_tier_prices():
    complete = ModelPrice(10, 50, 1, flex_input_per_1m=5, flex_output_per_1m=25)
    catalog.install_prices({"gpt-test": complete})
    catalog.install_prices({"gpt-test": ModelPrice(10, 50, 1)})
    assert get_pricing_for_model("gpt-test") == ("gpt-test", complete)


def test_conflicting_priority_rate_cannot_borrow_long_context_rates():
    primary = ModelPrice(10, 50, 1, priority_input_per_1m=25, priority_output_per_1m=125)
    secondary = replace(
        primary,
        priority_input_per_1m=20,
        priority_output_per_1m=100,
        priority_long_context_input_per_1m=40,
        priority_long_context_output_per_1m=150,
    )
    assert catalog.merge_catalogs({"m": primary}, {"m": secondary})["m"] == primary


def test_bundled_snapshot_covers_astra_without_network():
    prices = catalog.decode_snapshot(json.loads(catalog.BUNDLE_PATH.read_text()))
    assert "gpt-6-astra" in prices
    assert get_pricing_for_model("gpt-6-astra") == ("gpt-6-astra", prices["gpt-6-astra"])


@pytest.mark.parametrize("tier", ["priority", "flex"])
def test_litellm_tier_only_long_context_rates_are_used(tier):
    entry = {
        "litellm_provider": "openai",
        "mode": "chat",
        "input_cost_per_token": 1e-5,
        "output_cost_per_token": 5e-5,
        "cache_read_input_token_cost": 1e-6,
        f"input_cost_per_token_{tier}": 2e-5,
        f"output_cost_per_token_{tier}": 1e-4,
        f"cache_read_input_token_cost_{tier}": 2e-6,
        f"input_cost_per_token_above_272k_tokens_{tier}": 4e-5,
        f"output_cost_per_token_above_272k_tokens_{tier}": 1.5e-4,
        f"cache_read_input_token_cost_above_272k_tokens_{tier}": 4e-6,
    }
    price = catalog.parse_litellm({"gpt-test": entry})["gpt-test"]
    assert price.long_context_input_per_1m is None
    assert calculate_cost_from_usage(UsageTokens(300000, 1000, 100000), price, service_tier=tier) == 8.55
    assert calculate_cost_from_usage(UsageTokens(272000, 1000, 100000), price, service_tier=tier) == pytest.approx(3.74)
    assert calculate_cost_from_usage(UsageTokens(300000, 1000, 100000), price) == pytest.approx(2.15)
    # Another tier's long-context group cannot trigger guessed multipliers for this tier.
    other = "flex" if tier == "priority" else "priority"
    ordinary = replace(price, **{f"{other}_input_per_1m": 2, f"{other}_output_per_1m": 4})
    assert calculate_cost_from_usage(UsageTokens(300000, 1000, 100000), ordinary, service_tier=other) == pytest.approx(
        0.604
    )


@pytest.mark.parametrize("prefix", ["long_context_", "priority_long_context_", "flex_long_context_"])
@pytest.mark.parametrize("threshold", [None, 0])
def test_snapshot_rejects_long_context_rates_without_positive_threshold(prefix, threshold):
    values = {"input_per_1m": 10, "output_per_1m": 50, prefix + "input_per_1m": 20, prefix + "output_per_1m": 100}
    if threshold is not None:
        values["long_context_threshold_tokens"] = threshold
    with pytest.raises(ValueError, match="Missing context threshold"):
        catalog.decode_snapshot({"schema_version": 1, "models": {"gpt-test": values}})


def test_google_list_prices_enter_both_catalogs():
    flash = {"input": 0.75, "output": 3.75, "cache_read": 0.075, "input_audio": 0.75}
    dev = catalog.parse_models_dev(
        {"google": {"models": {"gemini-test-flash": {"modalities": {"output": ["text"]}, "cost": flash}}}}
    )
    assert dev["gemini-test-flash"] == ModelPrice(0.75, 3.75, 0.075)

    pro = {
        "litellm_provider": "gemini",
        "mode": "chat",
        "input_cost_per_token": 2e-6,
        "output_cost_per_token": 1.2e-5,
        "cache_read_input_token_cost": 2e-7,
        "input_cost_per_token_above_200k_tokens": 4e-6,
        "output_cost_per_token_above_200k_tokens": 1.8e-5,
        "cache_read_input_token_cost_above_200k_tokens": 4e-7,
    }
    prices = catalog.parse_litellm(
        {
            "gemini/gemini-test-pro": pro,
            "gemini-test-pro": {**pro, "litellm_provider": "vertex_ai-language-models"},
            "gemini/tuned/gemini-test-pro": pro,
            "gemini-unnamespaced": pro,
        }
    )
    assert set(prices) == {"gemini-test-pro"}
    price = prices["gemini-test-pro"]
    assert (price.input_per_1m, price.output_per_1m, price.cached_input_per_1m) == pytest.approx((2, 12, 0.2))
    assert price.long_context_threshold_tokens == 200_000
    assert (price.long_context_input_per_1m, price.long_context_output_per_1m) == pytest.approx((4, 18))
    assert price.cache_write_input_per_1m is None


def test_models_dev_names_cover_openai_text_models_and_survive_the_snapshot():
    names = catalog.parse_models_dev_names(
        {
            "openai": {
                "models": {
                    "GPT-5.5-Pro": {"name": " GPT-5.5 Pro ", "modalities": {"output": ["text"]}},
                    "gpt-image-2": {"name": "gpt-image-2", "modalities": {"output": ["image"]}},
                    "gpt-unnamed": {"modalities": {"output": ["text"]}},
                }
            },
            "anthropic": {"models": {"claude-test": {"name": "Claude Test", "modalities": {"output": ["text"]}}}},
        }
    )
    assert names == {"gpt-5.5-pro": "GPT-5.5 Pro"}
    snapshot = json.loads(catalog.encode_snapshot({"gpt-test": ModelPrice(1, 2)}, names))
    assert catalog.decode_snapshot_names(snapshot) == names
    assert catalog.decode_snapshot_names(json.loads(catalog.encode_snapshot({"gpt-test": ModelPrice(1, 2)}))) == {}


def test_bundled_snapshot_avoids_float_artifact_undercharge():
    raw = json.loads(catalog.BUNDLE_PATH.read_text())
    artifacts = [
        f"{model}.{field}={value!r}"
        for model, fields in raw["models"].items()
        for field, value in fields.items()
        if isinstance(value, float) and value != round(value, 9)
    ]
    assert artifacts == []

    luna = catalog.get_active_prices()["gpt-5.6-luna"]
    assert calculate_cost_microdollars_from_usage(UsageTokens(272_005, 10), luna, service_tier="flex") == 54_410
    assert calculate_cost_microdollars_from_usage(UsageTokens(272_001, 1), luna, service_tier="flex") == 54_401
