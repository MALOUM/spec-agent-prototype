"""Résumé des traces d'un run lu dans Langfuse 4 (API des observations v2)."""

from __future__ import annotations

import httpx

from spec_api.infrastructure.langfuse import LangfuseClient
from spec_api.infrastructure.tracing import run_trace_id


def client(handler) -> LangfuseClient:  # type: ignore[no-untyped-def]
    return LangfuseClient(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        host="http://langfuse.test",
        public_key="pk",
        secret_key="sk",
        public_url="http://localhost:3000",
        project_id="spec-agent",
    )


async def test_run_summary_counts_distinct_traces_across_pages() -> None:
    run_id = "20261222-000000-abcdef"
    main = run_trace_id(run_id)
    pages = {
        None: {
            "data": [
                {"id": "a", "traceId": main, "totalCost": 0.5},
                {"id": "b", "traceId": main, "totalCost": None},
            ],
            "meta": {"cursor": "next"},
        },
        "next": {"data": [{"id": "c", "traceId": "autre", "totalCost": 0.25}], "meta": {}},
    }
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/public/v2/observations"
        params = dict(request.url.params)
        seen.append(params)
        return httpx.Response(200, json=pages[params.get("cursor")])

    summary = await client(handler).run_summary(run_id)
    assert summary is not None
    assert (summary.traces, summary.total_cost_usd) == (2, 0.75)
    assert summary.url == f"http://localhost:3000/project/spec-agent/sessions/{run_id}"
    assert summary.trace_url == f"http://localhost:3000/project/spec-agent/traces/{main}"
    assert seen[0] == {"sessionId": run_id, "fields": "core,usage", "limit": "1000"}
    assert seen[1]["cursor"] == "next"


async def test_run_summary_without_data_or_when_langfuse_fails() -> None:
    empty = await client(lambda request: httpx.Response(200, json={"data": [], "meta": {}})).run_summary("r")
    assert empty is not None and (empty.traces, empty.total_cost_usd, empty.trace_url) == (0, 0.0, "")
    assert await client(lambda request: httpx.Response(503)).run_summary("r") is None
    assert await client(lambda request: httpx.Response(404)).run_summary("r") is None
