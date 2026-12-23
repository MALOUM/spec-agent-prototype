"""Sondes de santé des services dont dépend l'API, et liste des modèles servis par LiteLLM."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from spec_api.application.ports import ActivityFeed, ServiceHealth, WorkflowEngine
from spec_api.domain.errors import DomainError, UpstreamError

from .langfuse import LangfuseClient
from .s3 import S3ArtifactStore


class Probe:
    def __init__(self, name: str, label: str, url: str, check: Callable[[], Awaitable[str]]) -> None:
        self._name = name
        self._label = label
        self._url = url
        self._check = check

    async def check(self) -> ServiceHealth:
        started = time.perf_counter()
        try:
            detail, ok = await self._check(), True
        except DomainError as exc:
            detail, ok = exc.message, False
        except Exception as exc:  # une sonde ne doit jamais faire échouer la page d'état
            detail, ok = type(exc).__name__, False
        latency = int((time.perf_counter() - started) * 1000)
        return ServiceHealth(
            name=self._name, label=self._label, ok=ok, detail=detail, latency_ms=latency, url=self._url
        )


def database_probe(engine: AsyncEngine) -> Probe:
    async def check() -> str:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return "connectée"

    return Probe("database", "Base de données", "", check)


def s3_probe(store: S3ArtifactStore, url: str) -> Probe:
    async def check() -> str:
        await store.ping()
        return f"bucket {store.bucket}"

    return Probe("storage", "Stockage S3", url, check)


def http_probe(
    http: httpx.AsyncClient, name: str, label: str, base_url: str, path: str, public_url: str
) -> Probe:
    async def check() -> str:
        if not base_url:
            raise RuntimeError("non configuré")
        response = await http.get(f"{base_url.rstrip('/')}{path}", timeout=5)
        response.raise_for_status()
        return "en service"

    return Probe(name, label, public_url, check)


def redis_probe(feed: ActivityFeed) -> Probe:
    async def check() -> str:
        await feed.ping()
        return "en service"

    return Probe("redis", "Redis (suivi en direct)", "", check)


def worker_probe(engine: WorkflowEngine) -> Probe:
    """Sans worker connecté, les runs restent en file sans avancer."""

    async def check() -> str:
        count = await engine.active_workers()
        if count == 0:
            raise UpstreamError("Aucun worker connecté : les runs restent en attente.")
        return "1 worker connecté" if count == 1 else f"{count} workers connectés"

    return Probe("worker", "Worker (agent de rédaction)", "", check)


def langfuse_probe(client: LangfuseClient, public_url: str) -> Probe:
    async def check() -> str:
        if not client.enabled:
            raise RuntimeError("non configuré")
        version = await client.ping()
        return f"version {version}" if version else "en service"

    return Probe("langfuse", "Langfuse (traces et prompts)", public_url, check)


class LiteLLMCatalog:
    def __init__(self, http: httpx.AsyncClient, base_url: str, api_key: str) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    async def list_models(self) -> list[str]:
        if not self._base_url:
            return []
        try:
            response = await self._http.get(
                f"{self._base_url}/v1/models", headers={"Authorization": f"Bearer {self._api_key}"}, timeout=5
            )
            response.raise_for_status()
        except httpx.HTTPError:
            return []
        return sorted(str(item.get("id")) for item in response.json().get("data") or [])
