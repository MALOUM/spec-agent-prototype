"""Cas d'usage : état des services dont dépend l'application."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from .ports import HealthProbe, ModelCatalog, ServiceHealth


class SystemUseCases:
    def __init__(self, probes: Sequence[HealthProbe], models: ModelCatalog) -> None:
        self._probes = probes
        self._models = models

    async def health(self) -> list[ServiceHealth]:
        return list(await asyncio.gather(*(probe.check() for probe in self._probes)))

    async def models(self) -> list[str]:
        return await self._models.list_models()
