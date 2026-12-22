"""Tracing OpenTelemetry de l'API.

Inactif par défaut. Dès que `OTEL_EXPORTER_OTLP_ENDPOINT` (ou `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`)
est défini, chaque requête HTTP reçue et chaque appel sortant (Langfuse, LiteLLM) devient un span
envoyé en OTLP/HTTP au collecteur indiqué. Les variables standard `OTEL_*` s'appliquent
(`OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_SERVICE_NAME`, `OTEL_TRACES_SAMPLER`...).

Les sondes et les métriques ne sont pas tracées. Les journaux JSON portent `trace_id` et
`span_id`, ce qui permet de passer d'une ligne de journal à sa trace.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import MutableMapping
from typing import Any

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

EXCLUDED_URLS = "healthz,readyz,metrics"


def otlp_configured() -> bool:
    return bool(
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    )


def configure_tracing(app: FastAPI, exporter: SpanExporter | None = None) -> TracerProvider | None:
    """Instrumente l'application. `exporter` remplace l'export OTLP (tests)."""
    if exporter is None:
        if not otlp_configured():
            return None
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter()
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "spec-api")})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls=EXCLUDED_URLS)
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    return provider


def add_trace_ids(_logger: Any, _method: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Processeur structlog : ajoute la trace en cours à la ligne de journal."""
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event["trace_id"] = format(context.trace_id, "032x")
        event["span_id"] = format(context.span_id, "016x")
    return event


def run_trace_id(run_id: str) -> str:
    """Identifiant de la trace Langfuse d'un run.

    Le worker range toutes les tâches d'un run dans une trace dont l'identifiant est dérivé du
    `run_id` (`Langfuse.create_trace_id(seed=run_id)`, soit les 32 premiers caractères du
    SHA-256). Le recalculer ici permet de donner un lien direct sans interroger Langfuse.
    """
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]
