"""Fabrique de l'application FastAPI."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import resources

import structlog
from dishka import AsyncContainer, Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FastapiProvider, setup_dishka
from fastapi import APIRouter, FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from spec_api.application.ports import ArtifactStore
from spec_api.application.templates import TemplateUseCases
from spec_api.application.users import UserUseCases
from spec_api.domain.errors import DomainError
from spec_api.infrastructure.observability import RequestContextMiddleware, configure_logging
from spec_api.infrastructure.settings import Settings
from spec_api.infrastructure.tracing import configure_tracing
from spec_api.ioc import production_providers
from spec_api.presentation.errors import install_error_handlers
from spec_api.presentation.middleware import SecurityMiddleware
from spec_api.presentation.routers import auth, jira, po, prompts, qa, runs, system, templates, users

log = structlog.get_logger("startup")


class SettingsProvider(Provider):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings

    @provide(scope=Scope.APP)
    def settings(self) -> Settings:
        return self._settings


def build_container(settings: Settings, providers: list[Provider] | None = None) -> AsyncContainer:
    return make_async_container(
        SettingsProvider(settings), *(providers or production_providers()), FastapiProvider()
    )


async def bootstrap(container: AsyncContainer, settings: Settings) -> None:
    """Données de départ : bucket S3, premier administrateur, template par défaut."""
    store = await container.get(ArtifactStore)
    ensure_bucket = getattr(store, "ensure_bucket", None)
    if ensure_bucket is not None:
        try:
            await ensure_bucket()
        except Exception as exc:  # le stockage peut démarrer après l'API
            log.warning("bucket S3 non vérifié", error=type(exc).__name__)
    async with container() as scope:
        users = await scope.get(UserUseCases)
        if settings.admin_email and settings.admin_password:
            try:
                created = await users.ensure_first_admin(settings.admin_email, settings.admin_password)
            except DomainError as exc:
                raise RuntimeError(f"ADMIN_EMAIL ou ADMIN_PASSWORD invalide : {exc.message}") from exc
            if created:
                log.info("premier administrateur créé", email=created.email)
        templates_uc = await scope.get(TemplateUseCases)
        default = resources.files("spec_api.resources").joinpath("default-template.md").read_text("utf-8")
        await templates_uc.ensure_default("Spécification technique", default)


def create_app(settings: Settings | None = None, providers: list[Provider] | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)
    container = build_container(settings, providers)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await bootstrap(container, settings)
        yield
        await container.close()
        provider = getattr(app.state, "tracer_provider", None)
        if provider is not None:
            provider.shutdown()  # envoie les spans encore en attente

    app = FastAPI(
        title="Spec Agent API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.docs_enabled else None,
    )
    app.add_middleware(SecurityMiddleware)
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)

    api = APIRouter(prefix="/api/v1")
    for module in (auth, users, templates, runs, prompts, system, jira, po, qa):
        api.include_router(module.router)
    app.include_router(api)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(response: Response) -> dict[str, str]:
        engine = await container.get(AsyncEngine)
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception:
            response.status_code = 503
            return {"status": "base de données injoignable"}
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        # Non relayé par le proxy du frontend : réservé au réseau interne (Prometheus).
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    setup_dishka(container, app)
    provider = configure_tracing(app)
    if provider is not None:
        app.state.tracer_provider = provider
    return app


def run() -> None:
    import uvicorn

    uvicorn.run(
        "spec_api.main:create_app",
        factory=True,
        host="0.0.0.0",  # noqa: S104 - dans le conteneur ; seul le proxy du frontend y accède
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_config=None,
    )
