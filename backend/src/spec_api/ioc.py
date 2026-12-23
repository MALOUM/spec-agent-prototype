"""Composition de l'application avec Dishka.

Quatre fournisseurs, un par préoccupation. Les tests remplacent `GatewayProvider` (Hatchet, S3,
Langfuse, LiteLLM) par des doubles en mémoire et gardent tout le reste.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import timedelta

import httpx
import structlog
from dishka import Provider, Scope, provide
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from spec_api.application.auth import AuthContext, AuthUseCases, SessionPolicy
from spec_api.application.jira import JiraUseCases
from spec_api.application.po import BacklogUseCases
from spec_api.application.ports import (
    ActivityFeed,
    ArtifactStore,
    BacklogRepository,
    Clock,
    HealthProbe,
    JiraGateway,
    LoginThrottle,
    ModelCatalog,
    PasswordHasher,
    PromptRegistry,
    QaCampaignRepository,
    QaOperationRepository,
    RegenerationRepository,
    RepoArchive,
    RunRepository,
    SessionRepository,
    TemplateRepository,
    TokenService,
    TraceStore,
    UnitOfWork,
    UserRepository,
    WorkflowEngine,
    XrayGateway,
)
from spec_api.application.prompts import PromptUseCases
from spec_api.application.qa import QaUseCases
from spec_api.application.runs import RunUseCases
from spec_api.application.system import SystemUseCases
from spec_api.application.templates import TemplateUseCases
from spec_api.application.users import UserUseCases
from spec_api.infrastructure.activity import RedisActivityFeed
from spec_api.infrastructure.db.repositories import (
    SqlBacklogRepository,
    SqlQaCampaignRepository,
    SqlQaOperationRepository,
    SqlRegenerationRepository,
    SqlRunRepository,
    SqlSessionRepository,
    SqlTemplateRepository,
    SqlUnitOfWork,
    SqlUserRepository,
)
from spec_api.infrastructure.hatchet import HatchetWorkflowEngine
from spec_api.infrastructure.jira import JiraCloudClient
from spec_api.infrastructure.langfuse import LangfuseClient
from spec_api.infrastructure.probes import (
    LiteLLMCatalog,
    database_probe,
    http_probe,
    langfuse_probe,
    redis_probe,
    s3_probe,
    worker_probe,
)
from spec_api.infrastructure.s3 import S3ArtifactStore, ZipRepoArchive
from spec_api.infrastructure.security import (
    Argon2PasswordHasher,
    InMemoryLoginThrottle,
    SecretsTokenService,
    SystemClock,
)
from spec_api.infrastructure.settings import Settings
from spec_api.infrastructure.xray import XrayCloudClient

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class DatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    async def engine(self, settings: Settings) -> AsyncIterator[AsyncEngine]:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        yield engine
        await engine.dispose()

    @provide(scope=Scope.APP)
    def session_factory(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(engine, expire_on_commit=False)

    @provide(scope=Scope.REQUEST)
    async def session(self, factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    uow = provide(SqlUnitOfWork, provides=UnitOfWork, scope=Scope.REQUEST)
    users = provide(SqlUserRepository, provides=UserRepository, scope=Scope.REQUEST)
    sessions = provide(SqlSessionRepository, provides=SessionRepository, scope=Scope.REQUEST)
    templates = provide(SqlTemplateRepository, provides=TemplateRepository, scope=Scope.REQUEST)
    runs = provide(SqlRunRepository, provides=RunRepository, scope=Scope.REQUEST)
    regenerations = provide(SqlRegenerationRepository, provides=RegenerationRepository, scope=Scope.REQUEST)
    qa_campaigns = provide(SqlQaCampaignRepository, provides=QaCampaignRepository, scope=Scope.REQUEST)
    qa_operations = provide(SqlQaOperationRepository, provides=QaOperationRepository, scope=Scope.REQUEST)
    backlogs = provide(SqlBacklogRepository, provides=BacklogRepository, scope=Scope.REQUEST)


class SecurityProvider(Provider):
    scope = Scope.APP

    hasher = provide(Argon2PasswordHasher, provides=PasswordHasher)
    tokens = provide(SecretsTokenService, provides=TokenService)
    clock = provide(SystemClock, provides=Clock)

    @provide
    def throttle(self, settings: Settings) -> LoginThrottle:
        return InMemoryLoginThrottle(settings.login_max_attempts, settings.login_window_minutes * 60)

    @provide
    def session_policy(self, settings: Settings) -> SessionPolicy:
        return SessionPolicy(
            lifetime=timedelta(hours=settings.session_lifetime_hours),
            idle_timeout=timedelta(minutes=settings.session_idle_minutes),
        )


class GatewayProvider(Provider):
    """Adaptateurs vers les services externes : Hatchet, S3, Langfuse, LiteLLM."""

    scope = Scope.APP

    @provide
    async def http(self) -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            yield client

    @provide
    def s3(self, settings: Settings) -> S3ArtifactStore:
        return S3ArtifactStore(
            endpoint_url=settings.s3_endpoint_url, bucket=settings.s3_bucket, region=settings.aws_region
        )

    @provide
    def store(self, s3: S3ArtifactStore) -> ArtifactStore:
        return s3

    @provide
    def archive(self, store: ArtifactStore, settings: Settings) -> RepoArchive:
        return ZipRepoArchive(store, settings.cache_dir)

    @provide
    def engine(self, settings: Settings) -> WorkflowEngine:
        return HatchetWorkflowEngine(
            token=settings.hatchet_client_token, token_file=settings.hatchet_client_token_file
        )

    @provide
    def langfuse(self, http: httpx.AsyncClient, settings: Settings) -> LangfuseClient:
        return LangfuseClient(
            http,
            host=settings.langfuse_host,
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            public_url=settings.langfuse_public_url,
            project_id=settings.langfuse_project_id,
        )

    @provide
    def jira(self, http: httpx.AsyncClient, settings: Settings) -> JiraGateway:
        return JiraCloudClient(
            http,
            base_url=settings.jira_base_url,
            email=settings.jira_email,
            api_token=settings.jira_api_token,
        )

    @provide
    def prompts(self, langfuse: LangfuseClient) -> PromptRegistry:
        return langfuse

    @provide
    def traces(self, langfuse: LangfuseClient) -> TraceStore:
        return langfuse

    @provide
    async def activity(self, settings: Settings) -> AsyncIterator[ActivityFeed]:
        feed = RedisActivityFeed(settings.events_redis_url)
        yield feed
        await feed.close()

    @provide
    def models(self, http: httpx.AsyncClient, settings: Settings) -> ModelCatalog:
        return LiteLLMCatalog(http, settings.litellm_base_url, settings.litellm_api_key)

    @provide
    def xray(self, http: httpx.AsyncClient, settings: Settings) -> XrayGateway:
        return XrayCloudClient(
            http,
            base_url=settings.xray_base_url,
            client_id=settings.xray_client_id,
            client_secret=settings.xray_client_secret,
            jira_base_url=settings.jira_base_url,
        )

    @provide
    def probes(
        self,
        db: AsyncEngine,
        s3: S3ArtifactStore,
        langfuse: LangfuseClient,
        http: httpx.AsyncClient,
        settings: Settings,
        engine: WorkflowEngine,
        activity: ActivityFeed,
    ) -> Sequence[HealthProbe]:
        return [
            database_probe(db),
            s3_probe(s3, settings.s3_console_public_url),
            http_probe(
                http,
                "hatchet",
                "Hatchet (orchestration)",
                settings.hatchet_api_url,
                "/api/ready",
                settings.hatchet_public_url,
            ),
            http_probe(
                http,
                "litellm",
                "LiteLLM (passerelle des modèles)",
                settings.litellm_base_url,
                "/health/liveliness",
                settings.litellm_public_url,
            ),
            worker_probe(engine),
            *([redis_probe(activity)] if activity.enabled else []),
            langfuse_probe(langfuse, settings.langfuse_public_url),
        ]


class UseCaseProvider(Provider):
    scope = Scope.REQUEST

    auth = provide(AuthUseCases)
    users = provide(UserUseCases)
    templates = provide(TemplateUseCases)
    runs = provide(RunUseCases)
    qa = provide(QaUseCases)
    prompts = provide(PromptUseCases)
    system = provide(SystemUseCases)
    jira = provide(JiraUseCases)
    backlogs = provide(BacklogUseCases)

    @provide
    async def auth_context(self, request: Request, auth: AuthUseCases, settings: Settings) -> AuthContext:
        """Utilisateur de la requête : session lue dans le cookie, jeton CSRF exigé pour toute écriture.

        Il suffit à un endpoint de demander un `AuthContext` pour être protégé.
        """
        context = await auth.authenticate(request.cookies.get(settings.cookie_name))
        if request.method not in SAFE_METHODS:
            auth.check_csrf(context, request.headers.get("x-csrf-token"))
        structlog.contextvars.bind_contextvars(user_id=context.user.id)
        return context


def production_providers() -> list[Provider]:
    return [DatabaseProvider(), SecurityProvider(), GatewayProvider(), UseCaseProvider()]
