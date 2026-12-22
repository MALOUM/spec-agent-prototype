"""Adaptateur Langfuse : prompts (gestion des versions) et traces (coût d'un run).

Passe par l'API publique REST plutôt que par le SDK : deux endpoints suffisent, et l'API ne dépend
ainsi d'aucune version du SDK.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from spec_api.application.ports import TraceSummary
from spec_api.domain.errors import NotFoundError, UpstreamError
from spec_api.domain.prompts import APP_TAG, PromptSummary, PromptVersion
from spec_api.infrastructure.tracing import run_trace_id

PRODUCTION = "production"


def _config(raw: Any) -> tuple[str, list[str]]:
    config = raw if isinstance(raw, dict) else {}
    variables = [str(v) for v in config.get("variables") or [] if isinstance(v, str)]
    return str(config.get("description") or ""), variables


class LangfuseClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        host: str,
        public_key: str,
        secret_key: str,
        public_url: str,
        project_id: str,
    ) -> None:
        self._http = http
        self._host = host.rstrip("/")
        self._auth = httpx.BasicAuth(public_key, secret_key)
        self._public_url = public_url.rstrip("/")
        self._project_id = project_id
        self._enabled = bool(host and public_key and secret_key)

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._http.request(
                method, f"{self._host}{path}", auth=self._auth, timeout=10, **kwargs
            )
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Langfuse injoignable : {type(exc).__name__}") from exc
        if response.status_code == 404:
            raise NotFoundError("Prompt introuvable dans Langfuse.")
        if response.status_code >= 400:
            raise UpstreamError(f"Langfuse a répondu {response.status_code}.")
        return response.json()

    # -- prompts ------------------------------------------------------------------

    async def all(self) -> list[PromptSummary]:
        data = await self._request("GET", "/api/public/v2/prompts", params={"tag": APP_TAG, "limit": 100})
        items = []
        for item in data.get("data") or []:
            description, variables = _config(item.get("lastConfig"))
            updated = item.get("lastUpdatedAt")
            items.append(
                PromptSummary(
                    name=item["name"],
                    description=description,
                    variables=variables,
                    latest_version=max(item.get("versions") or [0]),
                    labels=list(item.get("labels") or []),
                    updated_at=datetime.fromisoformat(updated.replace("Z", "+00:00")) if updated else None,
                )
            )
        return sorted(items, key=lambda p: p.name)

    async def get(self, name: str, version: int | None = None) -> PromptVersion:
        params: dict[str, Any] = {"version": version} if version else {"label": PRODUCTION}
        path = f"/api/public/v2/prompts/{quote(name, safe='')}"
        data = await self._request("GET", path, params=params)
        listing = await self._request("GET", "/api/public/v2/prompts", params={"name": name, "limit": 1})
        versions = sorted((listing.get("data") or [{}])[0].get("versions") or [data["version"]], reverse=True)
        description, variables = _config(data.get("config"))
        prompt = data.get("prompt")
        return PromptVersion(
            name=data["name"],
            version=int(data["version"]),
            text=prompt if isinstance(prompt, str) else "",
            labels=list(data.get("labels") or []),
            description=description,
            variables=variables,
            commit_message=str(data.get("commitMessage") or ""),
            versions=versions,
        )

    async def publish(self, current: PromptVersion, text: str, commit_message: str) -> PromptVersion:
        body = {
            "type": "text",
            "name": current.name,
            "prompt": text,
            "labels": [PRODUCTION],
            "tags": [APP_TAG],
            "config": {"description": current.description, "variables": current.variables},
            "commitMessage": commit_message or None,
        }
        await self._request("POST", "/api/public/v2/prompts", json=body)
        return await self.get(current.name)

    def prompt_url(self, name: str) -> str:
        if not self._project_id:
            return self._public_url
        return f"{self._public_url}/project/{self._project_id}/prompts/{quote(name, safe='')}"

    # -- traces -------------------------------------------------------------------

    async def run_summary(self, run_id: str) -> TraceSummary | None:
        """Les appels au modèle d'un run sont regroupés dans une session Langfuse du même nom."""
        if not self._enabled:
            return None
        try:
            data = await self._request(
                "GET", "/api/public/traces", params={"sessionId": run_id, "limit": 100}
            )
        except (UpstreamError, NotFoundError):
            return None
        traces = data.get("data") or []
        meta = data.get("meta") or {}
        # Tant que Langfuse n'a pas fusionné ses écritures, `totalItems` compte plusieurs fois une
        # même trace : sur une seule page, le nombre de traces reçues fait foi.
        total = len(traces) if int(meta.get("totalPages") or 1) <= 1 else int(meta.get("totalItems") or 0)
        cost = sum(float(trace.get("totalCost") or 0) for trace in traces)
        url = f"{self._public_url}/project/{self._project_id}/sessions/{quote(run_id, safe='')}"
        trace_url = ""
        if any(trace.get("id") == run_trace_id(run_id) for trace in traces):
            trace_url = f"{self._public_url}/project/{self._project_id}/traces/{run_trace_id(run_id)}"
        return TraceSummary(traces=total, total_cost_usd=round(cost, 6), url=url, trace_url=trace_url)

    async def ping(self) -> str:
        data = await self._request("GET", "/api/public/health")
        return str(data.get("version") or "")
