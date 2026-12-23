from __future__ import annotations

import json

import pytest

from app.core.config.settings_cache import get_settings_cache
from app.core.openai.model_registry import get_model_registry
from app.db.models import DashboardSettings
from app.db.session import SessionLocal
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyCreateData, ApiKeysService
from app.modules.proxy.api import _is_codex_backend_catalog_model
from tests.integration import test_claude_provider_history as provider_fixtures
from tests.integration.test_settings_audit_changed_fields import _wait_for_settings_changed_audit_log

pytestmark = pytest.mark.integration
opus_pool = provider_fixtures.opus_pool

PATHS = ["/backend-api/codex/codex-lb/capabilities", "/v1/codex-lb/capabilities"]
MODES_PATH = "/api/settings/model-prediction-modes"


def _native_slugs() -> list[str]:
    return sorted(
        slug
        for slug, model in get_model_registry().get_models_with_fallback().items()
        if _is_codex_backend_catalog_model(model)
    )


def _capability(document: dict, capability_id: str) -> list[str]:
    (models,) = [capability["models"] for capability in document["capabilities"] if capability["id"] == capability_id]
    return models


def _prediction_models(document: dict) -> list[str]:
    return _capability(document, "composer_predictions")


async def _enable_api_key_auth() -> None:
    async with SessionLocal() as session:
        settings = await session.get(DashboardSettings, 1)
        assert settings is not None
        settings.api_key_auth_enabled = True
        await session.commit()
    await get_settings_cache().invalidate()


@pytest.mark.parametrize("path", PATHS)
async def test_capabilities_identify_codex_lb(async_client, path):
    response = await async_client.get(path)
    assert response.status_code == 200
    assert response.json() == {
        "object": "codex_lb.capabilities",
        "service": "codex-lb",
        "capabilities": [
            {"id": "composer_predictions", "models": _native_slugs()},
            {"id": "composer_predictions_manual", "models": []},
            {"id": "usage", "models": sorted(get_model_registry().get_models_with_fallback())},
        ],
    }


@pytest.mark.parametrize("path", PATHS)
async def test_routed_source_models_predict_only_on_demand(async_client, opus_pool, path):
    catalog = await async_client.get("/backend-api/codex/models", params={"client_version": "0.163.0"})
    assert catalog.status_code == 200, catalog.text
    catalog_slugs = {entry["slug"] for entry in catalog.json()["models"]}
    source_slugs = catalog_slugs - set(_native_slugs())
    assert source_slugs, "the Claude pool should add a routed model to the catalog"

    response = await async_client.get(path)
    assert response.status_code == 200
    models = _prediction_models(response.json())
    assert models == _native_slugs()
    assert not source_slugs & set(models)
    assert set(_capability(response.json(), "composer_predictions_manual")) == source_slugs


async def _set_mode(async_client, slug: str, mode: str) -> dict:
    response = await async_client.put(f"{MODES_PATH}/{slug}", json={"mode": mode})
    assert response.status_code == 200, response.text
    (entry,) = [model for model in response.json()["models"] if model["slug"] == slug]
    return entry


async def _prediction_lists(async_client) -> tuple[list[str], list[str]]:
    document = (await async_client.get(PATHS[0])).json()
    return _prediction_models(document), _capability(document, "composer_predictions_manual")


async def test_operator_modes_move_models_between_the_prediction_lists(async_client, opus_pool):
    on_demand, off, *_ = [slug for slug in _native_slugs() if slug.startswith("gpt-")]
    routed = provider_fixtures.MODEL

    entry = await _set_mode(async_client, routed, "automatic")
    assert (entry["predictionMode"], entry["defaultPredictionMode"]) == ("automatic", "on_demand")
    audit = await _wait_for_settings_changed_audit_log()
    assert audit.details is not None
    assert json.loads(audit.details) == {
        "changed_fields": ["model_prediction_modes"],
        "slug": routed,
        "mode": "automatic",
    }
    entry = await _set_mode(async_client, on_demand, "on_demand")
    assert (entry["predictionMode"], entry["defaultPredictionMode"]) == ("on_demand", "automatic")
    await _set_mode(async_client, off, "automatic")
    await _set_mode(async_client, off, "off")
    defaults = set(_native_slugs()) - {on_demand, off}
    assert await _prediction_lists(async_client) == (sorted({*defaults, routed}), [on_demand])

    for slug in (routed, on_demand, off):
        assert (await async_client.delete(f"{MODES_PATH}/{slug}")).status_code == 200
    assert await _prediction_lists(async_client) == (_native_slugs(), [routed])
    missing = await async_client.delete(f"{MODES_PATH}/{routed}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "model_prediction_mode_not_found"


async def test_redirected_model_predicts_like_the_model_that_serves_it(async_client, opus_pool):
    source, *others = _native_slugs()
    routed = provider_fixtures.MODEL
    redirected = await async_client.put(f"/api/settings/model-redirects/{source}", json={"targetModel": routed})
    assert redirected.status_code == 200, redirected.text

    assert await _prediction_lists(async_client) == (others, sorted([source, routed]))
    await _set_mode(async_client, routed, "off")
    assert await _prediction_lists(async_client) == (others, [])

    own_mode = await async_client.put(f"{MODES_PATH}/{source}", json={"mode": "automatic"})
    assert own_mode.status_code == 400
    assert own_mode.json()["error"]["code"] == "model_redirect_conflict"


async def test_prediction_modes_need_a_model_codex_can_predict_with(async_client):
    created = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "compatible",
            "baseUrl": "https://compatible.example.invalid/v1",
            "apiKey": "token",
            "supportsResponses": True,
            "models": [{"model": "compatible-model", "supportsStreaming": True}],
        },
    )
    assert created.status_code == 200, created.text

    for slug, code in (("compatible-model", "model_has_no_predictions"), ("unknown", "model_not_in_catalogue")):
        refused = await async_client.put(f"{MODES_PATH}/{slug}", json={"mode": "automatic"})
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == code
    invalid = await async_client.put(f"{MODES_PATH}/{_native_slugs()[0]}", json={"mode": "sometimes"})
    assert invalid.status_code == 422


@pytest.mark.parametrize("path", PATHS)
async def test_usage_covers_routed_source_models(async_client, opus_pool, path):
    response = await async_client.get(path)

    assert response.status_code == 200
    assert "anthropic/claude-opus-5-5" in _capability(response.json(), "usage")


@pytest.mark.parametrize("path", PATHS)
async def test_predictions_follow_the_key_model_allowlist(async_client, opus_pool, path):
    native, routed = _native_slugs()[0], provider_fixtures.MODEL
    await get_settings_cache().get()
    await _enable_api_key_auth()
    for allowed, automatic, on_demand in ((native, [native], []), (routed, [], [routed])):
        async with SessionLocal() as session:
            created = await ApiKeysService(ApiKeysRepository(session)).create_key(
                ApiKeyCreateData(name=f"key-{allowed}", allowed_models=[allowed], expires_at=None)
            )
        response = await async_client.get(path, headers={"Authorization": f"Bearer {created.key}"})
        assert response.status_code == 200
        assert _prediction_models(response.json()) == automatic
        assert _capability(response.json(), "composer_predictions_manual") == on_demand


@pytest.mark.parametrize("path", PATHS)
async def test_capabilities_require_the_proxy_api_key(async_client, path):
    await get_settings_cache().get()
    await _enable_api_key_auth()
    async with SessionLocal() as session:
        created = await ApiKeysService(ApiKeysRepository(session)).create_key(
            ApiKeyCreateData(name="capabilities-key", allowed_models=None, expires_at=None)
        )

    missing = await async_client.get(path)
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "invalid_api_key"

    valid = await async_client.get(path, headers={"Authorization": f"Bearer {created.key}"})
    assert valid.status_code == 200
    assert valid.json()["service"] == "codex-lb"
