"""Ports : ce dont les cas d'usage ont besoin, sans dépendre d'une technologie.

Les adaptateurs (Postgres, Hatchet, S3, Langfuse, LiteLLM) sont dans `infrastructure`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from spec_api.domain.jira import IssueDraft, IssueRef, JiraAccount, JiraIssueType, JiraProject
from spec_api.domain.po import Backlog
from spec_api.domain.prompts import PromptSummary, PromptVersion
from spec_api.domain.qa import Campaign, Operation
from spec_api.domain.runs import Regeneration, Run, RunStatus
from spec_api.domain.templates import Template
from spec_api.domain.users import Session, User

# -- persistance ----------------------------------------------------------------


class UnitOfWork(Protocol):
    async def commit(self) -> None: ...


class UserRepository(Protocol):
    async def get(self, user_id: str) -> User | None: ...
    async def get_by_email(self, email: str) -> User | None: ...
    async def all(self) -> list[User]: ...
    async def count(self) -> int: ...
    async def count_active_admins(self) -> int: ...
    async def add(self, user: User) -> None: ...
    async def update(self, user: User) -> None: ...


class SessionRepository(Protocol):
    async def get_by_token_hash(self, token_hash: str) -> Session | None: ...
    async def add(self, session: Session) -> None: ...
    async def touch(self, session_id: str, now: datetime) -> None: ...
    async def delete(self, session_id: str) -> None: ...
    async def delete_for_user(self, user_id: str, except_session_id: str | None = None) -> None: ...
    async def delete_expired(self, now: datetime) -> None: ...


class TemplateRepository(Protocol):
    async def get(self, template_id: str) -> Template | None: ...
    async def get_by_name(self, name: str) -> Template | None: ...
    async def all(self) -> list[Template]: ...
    async def add(self, template: Template) -> None: ...
    async def update(self, template: Template) -> None: ...
    async def delete(self, template_id: str) -> None: ...


class RunRepository(Protocol):
    async def get(self, run_id: str) -> Run | None: ...
    async def page(self, *, limit: int, offset: int) -> list[Run]: ...
    async def count(self) -> int: ...
    async def list_active(self, limit: int) -> list[Run]: ...
    async def add(self, run: Run) -> None: ...
    async def update(self, run: Run) -> None: ...
    async def delete(self, run_id: str) -> None: ...


class RegenerationRepository(Protocol):
    async def list_for_run(self, run_id: str) -> list[Regeneration]: ...
    async def add(self, regeneration: Regeneration) -> None: ...
    async def update(self, regeneration: Regeneration) -> None: ...


class QaCampaignRepository(Protocol):
    async def get(self, campaign_id: str) -> Campaign | None: ...
    async def page(self, *, limit: int, offset: int) -> list[Campaign]: ...
    async def count(self) -> int: ...
    async def list_active(self, limit: int) -> list[Campaign]: ...
    async def add(self, campaign: Campaign) -> None: ...
    async def update(self, campaign: Campaign) -> None: ...
    async def delete(self, campaign_id: str) -> None: ...


class QaOperationRepository(Protocol):
    async def list_for_campaign(self, campaign_id: str) -> list[Operation]: ...
    async def add(self, operation: Operation) -> None: ...
    async def update(self, operation: Operation) -> None: ...


class BacklogRepository(Protocol):
    async def get(self, backlog_id: str) -> Backlog | None: ...
    async def all(self, limit: int) -> list[Backlog]: ...
    async def add(self, backlog: Backlog) -> None: ...
    async def update(self, backlog: Backlog, expected_version: int | None = None) -> bool:
        """Faux si `expected_version` ne correspond plus à la version enregistrée."""
        ...

    async def delete(self, backlog_id: str) -> None: ...


# -- sécurité ---------------------------------------------------------------------


class PasswordHasher(Protocol):
    def hash(self, password: str) -> str: ...
    def verify(self, password_hash: str, password: str) -> bool: ...
    def needs_rehash(self, password_hash: str) -> bool: ...
    def dummy_verify(self, password: str) -> None:
        """Même coût qu'une vraie vérification, pour ne pas révéler qu'un compte n'existe pas."""
        ...


class TokenService(Protocol):
    def new_token(self) -> str: ...
    def new_id(self) -> str: ...
    def fingerprint(self, token: str) -> str: ...


class LoginThrottle(Protocol):
    def check(self, key: str) -> None:
        """Lève RateLimitedError si trop d'échecs récents pour cette clé."""
        ...

    def record_failure(self, key: str) -> None: ...
    def reset(self, key: str) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


# -- orchestration ------------------------------------------------------------------


@dataclass(frozen=True)
class WorkflowTask:
    name: str
    status: RunStatus
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class WorkflowState:
    status: RunStatus
    tasks: list[WorkflowTask]
    error: str = ""


class WorkflowEngine(Protocol):
    async def start_generation(
        self,
        *,
        run_id: str,
        template_key: str,
        repo: str,
        ref: str,
        source_zip_key: str,
        language: str,
        user: str,
        resume: bool = False,
    ) -> str: ...

    async def start_regeneration(self, *, run_id: str, section_id: str, feedback: str, user: str) -> str: ...
    async def start_chat(
        self,
        *,
        run_id: str,
        turn_id: str,
        message: str,
        author: str,
        comments: list[dict[str, str]],
        user: str,
    ) -> str: ...
    async def start_qa_extract(
        self, *, campaign_id: str, documents: list[dict[str, str]], language: str, user: str
    ) -> str: ...
    async def start_qa_refine(
        self,
        *,
        campaign_id: str,
        operation_id: str,
        documents: list[dict[str, str]],
        language: str,
        user: str,
    ) -> str: ...
    async def start_qa_generate(
        self,
        *,
        campaign_id: str,
        operation_id: str,
        requirement_ids: list[str],
        language: str,
        instructions: str,
        user: str,
    ) -> str: ...
    async def start_backlog(self, *, backlog_id: str, language: str, user: str) -> str: ...
    async def start_backlog_refine(self, *, backlog_id: str, turn_id: str, user: str) -> str: ...
    async def get_state(self, workflow_run_id: str) -> WorkflowState: ...
    async def cancel(self, workflow_run_id: str) -> None: ...
    async def active_workers(self) -> int:
        """Nombre de workers connectés à l'orchestrateur et prêts à traiter des tâches."""
        ...


# -- stockage -----------------------------------------------------------------------


class ArtifactStore(Protocol):
    async def put_text(
        self, key: str, text: str, content_type: str = "text/markdown; charset=utf-8"
    ) -> None: ...
    async def get_text(self, key: str) -> str | None: ...
    async def get_json(self, key: str) -> Any | None: ...
    async def exists(self, key: str) -> bool: ...
    async def list_keys(self, prefix: str) -> list[str]: ...
    async def upload_file(self, key: str, path: Path) -> None: ...
    async def download_file(self, key: str, path: Path) -> None: ...
    async def delete_prefix(self, prefix: str) -> None: ...
    async def delete(self, key: str) -> None: ...


@dataclass(frozen=True)
class SourceExcerpt:
    path: str
    first_line: int
    last_line: int
    total_lines: int
    lines: list[str]
    truncated: bool


@dataclass(frozen=True)
class ZipInfo:
    files: int
    uncompressed_bytes: int


class RepoArchive(Protocol):
    """Lecture du zip du dépôt analysé, sans jamais l'extraire ni exécuter son contenu."""

    async def read_excerpt(
        self, zip_key: str, path: str, first_line: int, last_line: int
    ) -> SourceExcerpt: ...
    def inspect(self, path: Path) -> ZipInfo:
        """Vérifie qu'un fichier déposé est un zip raisonnable. Lève InvalidInputError sinon."""
        ...


# -- prompts, traces, modèles ---------------------------------------------------------


class PromptRegistry(Protocol):
    @property
    def enabled(self) -> bool: ...
    async def all(self) -> list[PromptSummary]: ...
    async def get(self, name: str, version: int | None = None) -> PromptVersion: ...
    async def publish(self, current: PromptVersion, text: str, commit_message: str) -> PromptVersion: ...
    def prompt_url(self, name: str) -> str: ...


@dataclass(frozen=True)
class TraceSummary:
    traces: int
    total_cost_usd: float
    url: str
    # Lien direct vers la trace du run (toutes ses étapes) ; `url` pointe sur la session.
    trace_url: str = ""


@dataclass(frozen=True)
class ActivityEvent:
    """Un événement du fil d'activité d'un run. `id` est un curseur opaque et ordonné."""

    id: str
    data: dict[str, Any]


class ActivityFeed(Protocol):
    """Fil d'activité en direct écrit par le worker (texte en cours d'écriture, actions de l'agent)."""

    @property
    def enabled(self) -> bool: ...
    async def read(self, run_id: str, after: str, *, block_ms: int, limit: int) -> list[ActivityEvent]:
        """Événements postérieurs à `after`. Sans nouveauté, attend au plus `block_ms` millisecondes."""
        ...

    async def delete(self, run_id: str) -> None: ...
    async def failure(self, run_id: str, scope: str = "") -> dict[str, Any] | None:
        """Cause d'un échec notée par le worker, quand le stockage n'a pas pu la recevoir."""
        ...

    async def forget_failure(self, run_id: str) -> None: ...
    async def ping(self) -> None: ...


class TraceStore(Protocol):
    @property
    def enabled(self) -> bool: ...
    async def run_summary(self, run_id: str) -> TraceSummary | None: ...


@dataclass(frozen=True)
class ServiceHealth:
    name: str
    label: str
    ok: bool
    detail: str
    latency_ms: int
    url: str = ""


class HealthProbe(Protocol):
    async def check(self) -> ServiceHealth: ...


class ModelCatalog(Protocol):
    async def list_models(self) -> list[str]: ...


# -- Xray (Jira) ------------------------------------------------------------------------


@dataclass(frozen=True)
class XrayIssue:
    """Un ticket créé ou mis à jour par Xray : identifiant interne Jira et clé lisible."""

    id: str
    key: str


class XrayGateway(Protocol):
    """Xray Cloud : import des scénarios Gherkin comme tests, plan de test, exécution de test."""

    @property
    def enabled(self) -> bool: ...
    def browse_url(self, key: str) -> str:
        """Adresse du ticket dans Jira, vide si l'adresse de Jira n'est pas configurée."""
        ...

    async def check(self) -> None:
        """Vérifie les identifiants. Lève UpstreamError avec une raison lisible."""
        ...

    async def import_features(self, project_key: str, files: dict[str, str]) -> list[XrayIssue]: ...
    async def create_test_plan(self, project_key: str, summary: str, test_ids: list[str]) -> XrayIssue: ...
    async def add_tests_to_plan(self, plan_id: str, test_ids: list[str]) -> None: ...
    async def create_test_execution(
        self, project_key: str, summary: str, test_ids: list[str]
    ) -> XrayIssue: ...
    async def add_executions_to_plan(self, plan_id: str, execution_ids: list[str]) -> None: ...


# -- Jira ------------------------------------------------------------------------------


class JiraGateway(Protocol):
    """Jira du portail, commun aux applications qui y envoient leur travail (PO, QA)."""

    @property
    def enabled(self) -> bool: ...
    @property
    def base_url(self) -> str: ...
    def browse_url(self, key: str) -> str: ...
    async def myself(self) -> JiraAccount: ...
    async def projects(self) -> list[JiraProject]: ...
    async def issue_types(self, project_key: str) -> list[JiraIssueType]: ...
    async def create_issue(self, draft: IssueDraft) -> IssueRef: ...
    async def update_issue(self, key: str, draft: IssueDraft) -> IssueRef:
        """Lève JiraIssueGoneError si le ticket n'existe plus."""
        ...
