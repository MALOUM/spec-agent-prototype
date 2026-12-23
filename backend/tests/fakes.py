"""Doubles en mémoire des services externes (Hatchet, S3, Langfuse, LiteLLM)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from dishka import Provider, Scope, provide

from spec_api.application.ports import (
    ActivityEvent,
    ActivityFeed,
    ArtifactStore,
    HealthProbe,
    JiraGateway,
    ModelCatalog,
    PromptRegistry,
    RepoArchive,
    ServiceHealth,
    TraceStore,
    TraceSummary,
    WorkflowEngine,
    WorkflowState,
    WorkflowTask,
    XrayGateway,
    XrayIssue,
)
from spec_api.domain.errors import NotFoundError, UpstreamError
from spec_api.domain.jira import (
    IssueDraft,
    IssueRef,
    JiraAccount,
    JiraError,
    JiraIssueGoneError,
    JiraIssueType,
    JiraProject,
)
from spec_api.domain.prompts import PromptSummary, PromptVersion
from spec_api.domain.runs import STEPS, RunStatus
from spec_api.infrastructure.s3 import ZipRepoArchive
from spec_api.infrastructure.settings import Settings


class InMemoryStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put_text(self, key: str, text: str, content_type: str = "") -> None:
        self.objects[key] = text.encode()

    def put_json_now(self, key: str, value: Any) -> None:
        self.objects[key] = json.dumps(value).encode()

    async def get_text(self, key: str) -> str | None:
        data = self.objects.get(key)
        return data.decode() if data is not None else None

    async def get_json(self, key: str) -> Any | None:
        text = await self.get_text(key)
        return json.loads(text) if text is not None else None

    async def exists(self, key: str) -> bool:
        return key in self.objects

    async def list_keys(self, prefix: str) -> list[str]:
        return sorted(key for key in self.objects if key.startswith(prefix))

    async def upload_file(self, key: str, path: Path) -> None:
        self.objects[key] = path.read_bytes()

    async def download_file(self, key: str, path: Path) -> None:
        if key not in self.objects:
            raise NotFoundError("absent")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.objects[key])

    async def delete_prefix(self, prefix: str) -> None:
        for key in [k for k in self.objects if k.startswith(prefix)]:
            del self.objects[key]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


class FakeEngine:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []
        self.states: dict[str, WorkflowState] = {}
        self.cancelled: list[str] = []
        self.down = False
        self.workers = 1

    def _start(self, kind: str, payload: dict[str, Any]) -> str:
        if self.down:
            raise UpstreamError("Hatchet injoignable")
        workflow_id = f"wf-{len(self.started) + 1}"
        self.started.append({"kind": kind, "id": workflow_id, **payload})
        self.states[workflow_id] = WorkflowState(status=RunStatus.QUEUED, tasks=[])
        return workflow_id

    async def start_generation(self, **payload: Any) -> str:
        return self._start("generate", payload)

    async def start_regeneration(self, **payload: Any) -> str:
        return self._start("regenerate", payload)

    async def start_chat(self, **payload: Any) -> str:
        return self._start("chat", payload)

    async def start_qa_extract(self, **payload: Any) -> str:
        return self._start("qa-extract", payload)

    async def start_qa_refine(self, **payload: Any) -> str:
        return self._start("qa-refine", payload)

    async def start_qa_generate(self, **payload: Any) -> str:
        return self._start("qa-generate", payload)

    async def start_backlog(self, **payload: Any) -> str:
        return self._start("backlog", payload)

    async def start_backlog_refine(self, **payload: Any) -> str:
        return self._start("backlog-refine", payload)

    def finish(self, workflow_id: str, status: RunStatus = RunStatus.COMPLETED, error: str = "") -> None:
        """Termine un workflow à tâche unique (backlog, affinage)."""
        task = WorkflowTask(name="task", status=status, error=error)
        self.states[workflow_id] = WorkflowState(status=status, tasks=[task], error=error)

    async def get_state(self, workflow_run_id: str) -> WorkflowState:
        if self.down:
            raise UpstreamError("Hatchet injoignable")
        return self.states[workflow_run_id]

    async def cancel(self, workflow_run_id: str) -> None:
        self.cancelled.append(workflow_run_id)

    async def active_workers(self) -> int:
        return self.workers

    def advance(self, workflow_id: str, *, done: int, status: RunStatus, error: str = "") -> None:
        """Marque les `done` premières étapes terminées, la suivante en cours (ou en échec)."""
        tasks = [WorkflowTask(name=name, status=RunStatus.COMPLETED) for name, _ in STEPS[:done]]
        if done < len(STEPS) and status is not RunStatus.COMPLETED:
            current = RunStatus.FAILED if status is RunStatus.FAILED else RunStatus.RUNNING
            tasks.append(WorkflowTask(name=STEPS[done][0], status=current, error=error))
        self.states[workflow_id] = WorkflowState(status=status, tasks=tasks, error=error)


class FakeLangfuse:
    enabled = True

    def __init__(self) -> None:
        self.prompts: dict[str, list[PromptVersion]] = {
            "spec-section-system": [
                PromptVersion(
                    name="spec-section-system",
                    version=1,
                    text="Tu rédiges en {{language}}.",
                    labels=["production", "latest"],
                    description="Consignes du rédacteur",
                    variables=["language"],
                    versions=[1],
                )
            ]
        }

    async def all(self) -> list[PromptSummary]:
        return [
            PromptSummary(
                name=name,
                description=versions[-1].description,
                variables=versions[-1].variables,
                latest_version=versions[-1].version,
                labels=versions[-1].labels,
                updated_at=None,
            )
            for name, versions in self.prompts.items()
        ]

    async def get(self, name: str, version: int | None = None) -> PromptVersion:
        versions = self.prompts.get(name)
        if not versions:
            raise NotFoundError("Prompt introuvable dans Langfuse.")
        found = next((v for v in versions if v.version == version), None) if version else versions[-1]
        if found is None:
            raise NotFoundError("Version introuvable.")
        return replace(found, versions=[v.version for v in reversed(versions)])

    async def publish(self, current: PromptVersion, text: str, commit_message: str) -> PromptVersion:
        versions = self.prompts[current.name]
        versions.append(
            replace(current, version=versions[-1].version + 1, text=text, commit_message=commit_message)
        )
        return await self.get(current.name)

    def prompt_url(self, name: str) -> str:
        return f"http://langfuse.test/prompts/{name}"

    async def run_summary(self, run_id: str) -> TraceSummary | None:
        return TraceSummary(
            traces=3,
            total_cost_usd=0.42,
            url=f"http://langfuse.test/sessions/{run_id}",
            trace_url=f"http://langfuse.test/traces/{run_id}",
        )


class FakeProbe:
    async def check(self) -> ServiceHealth:
        return ServiceHealth(name="database", label="Base de données", ok=True, detail="ok", latency_ms=1)


class FakeCatalog:
    async def list_models(self) -> list[str]:
        return ["spec-writer", "spec-indexer"]


class FakeActivityFeed:
    enabled = True

    def __init__(self) -> None:
        self.events: dict[str, list[ActivityEvent]] = {}
        self.deleted: list[str] = []
        self.failures: dict[tuple[str, str], dict[str, Any]] = {}

    def push(self, run_id: str, **data: Any) -> str:
        items = self.events.setdefault(run_id, [])
        event_id = f"{len(items) + 1}-0"
        items.append(ActivityEvent(id=event_id, data=data))
        return event_id

    async def read(self, run_id: str, after: str, *, block_ms: int, limit: int) -> list[ActivityEvent]:
        position = int(after.split("-")[0])
        return [e for e in self.events.get(run_id, []) if int(e.id.split("-")[0]) > position][:limit]

    async def ping(self) -> None:
        return None

    async def failure(self, run_id: str, scope: str = "") -> dict[str, Any] | None:
        return self.failures.get((run_id, scope))

    async def forget_failure(self, run_id: str) -> None:
        self.failures.pop((run_id, ""), None)

    async def delete(self, run_id: str) -> None:
        self.deleted.append(run_id)
        self.events.pop(run_id, None)


class FakeXray:
    """Xray en mémoire : chaque scénario importé devient un test, numéroté dans le projet."""

    def __init__(self) -> None:
        self.enabled = True
        self.imports: list[tuple[str, dict[str, str]]] = []
        self.plans: dict[str, dict[str, Any]] = {}
        self.executions: dict[str, dict[str, Any]] = {}
        self.fail_plan = False
        self._next = 100

    def browse_url(self, key: str) -> str:
        return f"https://jira.test/browse/{key}" if key else "https://jira.test"

    async def check(self) -> None:
        return None

    def _issue(self, project_key: str) -> XrayIssue:
        self._next += 1
        return XrayIssue(id=str(10_000 + self._next), key=f"{project_key}-{self._next}")

    async def import_features(self, project_key: str, files: dict[str, str]) -> list[XrayIssue]:
        self.imports.append((project_key, files))
        count = sum(text.count("Scenario") for text in files.values())
        return [self._issue(project_key) for _ in range(count)]

    async def create_test_plan(self, project_key: str, summary: str, test_ids: list[str]) -> XrayIssue:
        if self.fail_plan:
            raise UpstreamError("Xray a refusé la requête : type de ticket Test Plan absent du projet.")
        issue = self._issue(project_key)
        self.plans[issue.id] = {"summary": summary, "tests": list(test_ids), "executions": []}
        return issue

    async def add_tests_to_plan(self, plan_id: str, test_ids: list[str]) -> None:
        self.plans[plan_id]["tests"] += test_ids

    async def create_test_execution(self, project_key: str, summary: str, test_ids: list[str]) -> XrayIssue:
        issue = self._issue(project_key)
        self.executions[issue.id] = {"summary": summary, "tests": list(test_ids)}
        return issue

    async def add_executions_to_plan(self, plan_id: str, execution_ids: list[str]) -> None:
        self.plans[plan_id]["executions"] += execution_ids


class FakeJira:
    """Jira en mémoire : garde les tickets créés, dans l'ordre, avec leur parent."""

    base_url = "https://exemple.atlassian.net"

    def __init__(self) -> None:
        self.enabled = True
        self.issues: dict[str, IssueDraft] = {}
        self.calls: list[tuple[str, str]] = []
        self.refuse: set[str] = set()
        self.gone: set[str] = set()
        self.error: JiraError | None = None
        self.types = [
            JiraIssueType(id="10000", name="Epic", level=1),
            JiraIssueType(id="10001", name="Story", level=0),
            JiraIssueType(id="10002", name="Sous-tâche", level=-1, subtask=True),
        ]

    def browse_url(self, key: str) -> str:
        return f"{self.base_url}/browse/{key}"

    def _check(self) -> None:
        if self.error:
            raise self.error

    async def myself(self) -> JiraAccount:
        self._check()
        return JiraAccount(display_name="Compte de service", email="service@example.com")

    async def projects(self) -> list[JiraProject]:
        self._check()
        return [JiraProject(key="DEMO", name="Démonstration"), JiraProject(key="WEB", name="Site web")]

    async def issue_types(self, project_key: str) -> list[JiraIssueType]:
        self._check()
        return list(self.types)

    async def create_issue(self, draft: IssueDraft) -> IssueRef:
        self._check()
        if draft.summary in self.refuse:
            raise JiraError(f"Jira a refusé de créer le ticket « {draft.summary} » (HTTP 400).")
        key = f"{draft.project_key}-{len(self.issues) + 1}"
        self.issues[key] = draft
        self.calls.append(("create", key))
        return IssueRef(key=key, url=self.browse_url(key))

    async def update_issue(self, key: str, draft: IssueDraft) -> IssueRef:
        self._check()
        if key in self.gone or key not in self.issues:
            raise JiraIssueGoneError(f"Le ticket {key} n'existe plus dans Jira.")
        self.issues[key] = draft
        self.calls.append(("update", key))
        return IssueRef(key=key, url=self.browse_url(key))


class Fakes:
    def __init__(self) -> None:
        self.xray = FakeXray()
        self.activity = FakeActivityFeed()
        self.store = InMemoryStore()
        self.engine = FakeEngine()
        self.langfuse = FakeLangfuse()
        self.jira = FakeJira()


class FakeGatewayProvider(Provider):
    scope = Scope.APP

    def __init__(self, fakes: Fakes) -> None:
        super().__init__()
        self._fakes = fakes

    @provide
    def store(self) -> ArtifactStore:
        return self._fakes.store

    @provide
    def archive(self, store: ArtifactStore, settings: Settings) -> RepoArchive:
        return ZipRepoArchive(store, settings.cache_dir)

    @provide
    def engine(self) -> WorkflowEngine:
        return self._fakes.engine

    @provide
    def jira(self) -> JiraGateway:
        return self._fakes.jira

    @provide
    def prompts(self) -> PromptRegistry:
        return self._fakes.langfuse

    @provide
    def traces(self) -> TraceStore:
        return self._fakes.langfuse

    @provide
    def activity(self) -> ActivityFeed:
        return self._fakes.activity

    @provide
    def models(self) -> ModelCatalog:
        return FakeCatalog()

    @provide
    def xray(self) -> XrayGateway:
        return self._fakes.xray

    @provide
    def probes(self) -> Sequence[HealthProbe]:
        return [FakeProbe()]
