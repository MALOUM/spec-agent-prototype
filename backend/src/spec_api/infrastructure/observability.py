"""Journaux structurés (JSON), identifiant de requête et métriques Prometheus."""

from __future__ import annotations

import logging
import re
import sys
import time
import uuid

import structlog
from prometheus_client import Counter, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .tracing import add_trace_ids

REQUESTS = Counter("spec_api_http_requests_total", "Requêtes HTTP", ["method", "route", "status"])
DURATION = Histogram("spec_api_http_request_duration_seconds", "Durée des requêtes HTTP", ["method", "route"])
RUNS_CREATED = Counter("spec_api_runs_created_total", "Runs lancés", ["source"])
REGENERATIONS = Counter("spec_api_regenerations_total", "Sections régénérées")
CHAT_TURNS = Counter("spec_api_chat_turns_total", "Messages envoyés à l'agent orchestrateur")
QA_CAMPAIGNS = Counter("spec_api_qa_campaigns_total", "Agent QA : spécifications chargées")
QA_GENERATIONS = Counter("spec_api_qa_generations_total", "Agent QA : générations de cas de test")
QA_PUSHES = Counter("spec_api_qa_pushes_total", "Agent QA : envois vers Xray")
LOGINS = Counter("spec_api_logins_total", "Tentatives de connexion", ["result"])

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def configure_logging(level: str) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            add_trace_ids,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(level=level.upper(), stream=sys.stdout, format="%(message)s")
    # Les requêtes sont déjà journalisées par le middleware ci-dessous.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)


class RequestContextMiddleware:
    """Attribue un identifiant à chaque requête, la journalise et la compte.

    Middleware ASGI pur : il ne met pas le corps en mémoire, les dépôts de zip restent en flux.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._log = structlog.get_logger("http")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        incoming = headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                message.setdefault("headers", []).append((b"x-request-id", request_id.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            route = getattr(scope.get("route"), "path", None) or "autre"
            method = str(scope.get("method", ""))
            REQUESTS.labels(method, route, str(status)).inc()
            DURATION.labels(method, route).observe(elapsed)
            if route not in ("/healthz", "/readyz", "/metrics"):
                self._log.info(
                    "requête",
                    method=method,
                    path=scope.get("path"),
                    status=status,
                    duration_ms=round(elapsed * 1000, 1),
                    client=headers.get("x-forwarded-for", "").split(",")[0].strip() or None,
                )
