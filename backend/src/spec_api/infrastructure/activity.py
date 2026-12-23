"""Lecture du fil d'activité des runs dans Redis (un flux `XADD` par run, écrit par le worker)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from redis.asyncio import Redis

from spec_api.application.ports import ActivityEvent

log = structlog.get_logger("activity")


def stream_key(run_id: str) -> str:
    # Même clé que le worker (`spec_agent/live.py`) ; un test de contrat vérifie l'accord.
    return f"spec-agent:run:{run_id}:events"


def failure_key(run_id: str, scope: str = "") -> str:
    # Même clé que le worker (`spec_agent/live.py`).
    return f"spec-agent:run:{run_id}:error:{scope}" if scope else f"spec-agent:run:{run_id}:error"


class RedisActivityFeed:
    def __init__(self, url: str, client: Any = None) -> None:
        self._enabled = bool(url) or client is not None
        self._redis: Any = client
        if client is None and url:
            self._redis = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2)

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def read(self, run_id: str, after: str, *, block_ms: int, limit: int) -> list[ActivityEvent]:
        if not self._enabled:
            await asyncio.sleep(block_ms / 1000)
            return []
        try:
            reply = await self._redis.xread(
                {stream_key(run_id): after or "0"}, count=limit, block=block_ms if block_ms > 0 else None
            )
        except Exception as exc:
            # Redis absent : le suivi en direct s'interrompt, le reste de l'écran continue de vivre.
            log.warning("fil d'activité illisible", error=type(exc).__name__)
            await asyncio.sleep(min(block_ms, 2000) / 1000)
            return []
        events: list[ActivityEvent] = []
        for _stream, entries in reply or []:
            for entry_id, fields in entries:
                try:
                    data = json.loads(fields.get("e", "{}"))
                except (TypeError, ValueError):
                    continue
                if isinstance(data, dict):
                    events.append(ActivityEvent(id=str(entry_id), data=data))
        return events

    async def delete(self, run_id: str) -> None:
        if not self._enabled:
            return
        try:
            await self._redis.delete(stream_key(run_id))
        except Exception as exc:
            log.warning("fil d'activité non supprimé", error=type(exc).__name__)

    async def failure(self, run_id: str, scope: str = "") -> dict[str, Any] | None:
        if not self._enabled:
            return None
        try:
            raw = await self._redis.get(failure_key(run_id, scope))
            data = json.loads(raw) if raw else None
        except Exception as exc:
            log.warning("cause de l'échec illisible dans Redis", error=type(exc).__name__)
            return None
        return data if isinstance(data, dict) else None

    async def forget_failure(self, run_id: str) -> None:
        if not self._enabled:
            return
        try:
            await self._redis.delete(failure_key(run_id))
        except Exception as exc:
            log.warning("cause de l'échec non effacée", error=type(exc).__name__)

    async def ping(self) -> None:
        if not self._enabled:
            raise RuntimeError("non configuré")
        await self._redis.ping()

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
