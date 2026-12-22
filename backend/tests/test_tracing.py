"""Tracing OpenTelemetry de l'API."""

import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from spec_api.infrastructure import tracing


class Collector(SpanExporter):
    def __init__(self) -> None:
        self.spans: list = []

    def export(self, spans):  # type: ignore[no-untyped-def]
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


def make_app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/v1/runs/{run_id}")
    async def run(run_id: str) -> dict[str, str]:
        event = tracing.add_trace_ids(None, "info", {})
        return {"trace_id": event.get("trace_id", "")}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def test_inactif_sans_collecteur(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    assert tracing.configure_tracing(make_app()) is None
    assert tracing.add_trace_ids(None, "info", {"event": "x"}) == {"event": "x"}


def test_une_requete_devient_un_span_et_les_sondes_sont_ignorees() -> None:
    app, collector = make_app(), Collector()
    provider = tracing.configure_tracing(app, exporter=collector)
    assert provider is not None
    try:
        with TestClient(app) as client:
            body = client.get("/api/v1/runs/abc?jeton=secret").json()
            client.get("/healthz")
        provider.force_flush()
        servers = [span for span in collector.spans if span.kind.name == "SERVER"]
        assert len(servers) == 1
        span = servers[0]
        # Le nom porte le gabarit de route, pas l'identifiant : pas d'explosion de cardinalité.
        assert span.name == "GET /api/v1/runs/{run_id}"
        assert span.resource.attributes["service.name"] == "spec-api"
        # Les journaux écrits pendant la requête portent la même trace.
        assert body["trace_id"] == format(span.context.trace_id, "032x")
    finally:
        FastAPIInstrumentor.uninstrument_app(app)
        HTTPXClientInstrumentor().uninstrument()
        provider.shutdown()


def test_identifiant_de_trace_d_un_run() -> None:
    assert tracing.run_trace_id("run-1") == hashlib.sha256(b"run-1").hexdigest()[:32]
    assert tracing.run_trace_id("run-1") == "4e65d3fbe8ad6535681b021b30785b12"
