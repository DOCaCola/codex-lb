"""How Codex may predict the next message for a model's chats.

The mode decides which list of the ``codex-lb/capabilities`` document names a model. It is a
statement to clients: requests labelled as predictions are served whatever the mode.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache.dashboard_rows import DashboardRowsCache


class PredictionMode(StrEnum):
    AUTOMATIC = "automatic"
    ON_DEMAND = "on_demand"
    OFF = "off"


class ModelPredictionModesCache(DashboardRowsCache[Mapping[str, PredictionMode]]):
    """Process-wide snapshot of the modes the operator set, by slug."""

    async def _load(self, session: AsyncSession) -> Mapping[str, PredictionMode]:
        from app.modules.settings.repository import ModelPredictionModesRepository

        return await ModelPredictionModesRepository(session).by_slug()


_cache = ModelPredictionModesCache()


def get_model_prediction_modes_cache() -> ModelPredictionModesCache:
    return _cache
