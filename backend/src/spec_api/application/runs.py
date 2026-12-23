"""Cas d'usage : lancer un run, suivre sa progression, relire et régénérer une section."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from spec_api.domain.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    UpstreamError,
)
from spec_api.domain.runs import (
    PassageComment,
    Regeneration,
    Run,
    RunStatus,
    SourceKind,
    Step,
    StepState,
    check_chat_message,
    check_feedback,
    check_language,
    check_passage_comments,
    check_ref,
    check_run_id,
    check_section_id,
    check_source_path,
    initial_steps,
    new_run_id,
    normalize_repo,
)
from spec_api.domain.templates import validate_template
from spec_api.domain.users import User

from .ports import (
    ActivityFeed,
    ArtifactStore,
    Clock,
    RegenerationRepository,
    RepoArchive,
    RunRepository,
    SourceExcerpt,
    TemplateRepository,
    TokenService,
    TraceStore,
    TraceSummary,
    UnitOfWork,
    UserRepository,
    WorkflowEngine,
    WorkflowState,
)

_UPLOAD_KEY = re.compile(r"^uploads/[0-9a-f]{32}/[0-9a-f]{32}\.zip$")
_LABEL = re.compile(r"^[\w][\w./ ()+@\-]{0,99}$")
_HISTORY = re.compile(r"\.(v(\d+)|avant-relecture)\.md$")
MAX_EXCERPT_LINES = 400
# Nombre de runs en cours resynchronisés avec Hatchet à chaque affichage de la liste.
MAX_REFRESH = 20

_STEP_STATES = {
    RunStatus.QUEUED: StepState.PENDING,
    RunStatus.RUNNING: StepState.RUNNING,
    RunStatus.COMPLETED: StepState.DONE,
    RunStatus.FAILED: StepState.FAILED,
    RunStatus.CANCELLED: StepState.CANCELLED,
}


@dataclass(frozen=True)
class SectionProgress:
    id: str
    title: str
    written: bool


@dataclass(frozen=True)
class RunDetail:
    run: Run
    steps: list[Step]
    sections: list[SectionProgress]
    context_mode: str
    file_count: int
    regenerations: list[Regeneration]


@dataclass(frozen=True)
class SectionView:
    id: str
    title: str
    instructions: str
    static_text: str
    markdown: str
    version: int
    feedback: str
    model: str
    generated_at: str
    tool_calls: int
    checks: dict[str, Any]
    review: dict[str, Any] | None
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SectionVersion:
    label: str
    version: int | None
    markdown: str


@dataclass(frozen=True)
class UploadedZip:
    key: str
    filename: str
    size: int
    files: int


def short_error(message: str, limit: int = 500) -> str:
    """Dernière ligne utile d'une erreur : les traces complètes restent dans Hatchet."""
    lines = [
        line.strip()
        for line in message.splitlines()
        if line.strip() and not line.strip().startswith(("|", "+", "File ", "^", "Traceback"))
    ]
    text = lines[-1] if lines else message.strip()
    return text[:limit]


UNKNOWN_CAUSE = (
    "La cause de l'échec n'a pas pu être enregistrée. Elle figure dans les journaux du worker "
    "(docker compose logs worker) et dans Hatchet."
)


def readable_error(message: str) -> str:
    """Hatchet ne renvoie parfois qu'un identifiant technique : il n'apprend rien à l'utilisateur."""
    text = short_error(message) if message else ""
    return UNKNOWN_CAUSE if "__hatchet_error_metadata__" in text else text


def recorded_error(record: Any) -> str:
    """Phrase écrite par le worker au moment de l'échec (`error.json`), avec son conseil."""
    if not isinstance(record, dict) or not str(record.get("message") or "").strip():
        return ""
    parts = [str(record["message"]).strip(), str(record.get("hint") or "").strip()]
    return " ".join(part for part in parts if part)[:700]


def steps_from_state(state: WorkflowState) -> list[Step]:
    by_name = {task.name: task for task in state.tasks}
    steps = initial_steps()
    for step in steps:
        task = by_name.get(step.name)
        if task is None:
            continue
        step.state = _STEP_STATES[task.status]
        step.error = readable_error(task.error)
        step.started_at = task.started_at
        step.finished_at = task.finished_at
    return steps


@dataclass(frozen=True)
class ChatView:
    """Conversation avec l'agent orchestrateur. `pending_turn` : tour auquel l'agent répond encore."""

    messages: list[dict[str, Any]]
    pending_turn: str


class RunUseCases:
    def __init__(
        self,
        runs: RunRepository,
        regenerations: RegenerationRepository,
        templates: TemplateRepository,
        users: UserRepository,
        engine: WorkflowEngine,
        store: ArtifactStore,
        archive: RepoArchive,
        traces: TraceStore,
        activity: ActivityFeed,
        tokens: TokenService,
        clock: Clock,
        uow: UnitOfWork,
    ) -> None:
        self._runs = runs
        self._activity = activity
        self._regenerations = regenerations
        self._templates = templates
        self._users = users
        self._engine = engine
        self._store = store
        self._archive = archive
        self._traces = traces
        self._tokens = tokens
        self._clock = clock
        self._uow = uow

    # -- création ---------------------------------------------------------------

    async def store_upload(self, actor: User, path: Path, filename: str, size: int) -> UploadedZip:
        info = self._archive.inspect(path)
        key = f"uploads/{actor.id}/{self._tokens.new_id()}.zip"
        await self._store.upload_file(key, path)
        return UploadedZip(key=key, filename=filename[:200], size=size, files=info.files)

    async def create(
        self, actor: User, *, repo: str, ref: str, zip_key: str, template_id: str, language: str
    ) -> Run:
        ref = check_ref(ref)
        language = check_language(language)
        if zip_key:
            # Seuls les zips déposés par l'utilisateur lui-même sont acceptés : pas de clé S3 arbitraire.
            if not _UPLOAD_KEY.match(zip_key) or not zip_key.startswith(f"uploads/{actor.id}/"):
                raise InvalidInputError("Archive inconnue : déposez d'abord le zip du dépôt.")
            if not await self._store.exists(zip_key):
                raise InvalidInputError("Archive introuvable : déposez à nouveau le zip du dépôt.")
            label = repo.strip() or "depot.zip"
            if not _LABEL.match(label):
                raise InvalidInputError("Nom du dépôt invalide.")
            kind, ref = SourceKind.ZIP, ""
        else:
            label = normalize_repo(repo)
            kind = SourceKind.GITHUB

        template = await self._templates.get(template_id)
        if template is None:
            raise NotFoundError("Template introuvable.")
        validate_template(template.name, template.content)

        now = self._clock.now()
        run = Run(
            id=new_run_id(now),
            repo=label,
            ref=ref,
            source_kind=kind,
            source_zip_key=zip_key,
            template_id=template.id,
            template_name=template.name,
            language=language,
            status=RunStatus.QUEUED,
            workflow_run_id="",
            error="",
            created_by=actor.id,
            created_at=now,
            steps=initial_steps(),
        )
        template_key = f"{run.prefix}/template.md"
        await self._store.put_text(template_key, template.content)
        run.workflow_run_id = await self._engine.start_generation(
            run_id=run.id,
            template_key=template_key,
            repo=label,
            ref=ref,
            source_zip_key=zip_key,
            language=language,
            user=actor.email,
        )
        await self._runs.add(run)
        await self._uow.commit()
        return run

    # -- lecture ----------------------------------------------------------------

    async def author_names(self) -> dict[str, str]:
        return {user.id: user.display_name for user in await self._users.all()}

    async def page(self, *, limit: int, offset: int) -> tuple[list[Run], int]:
        for run in await self._runs.list_active(MAX_REFRESH):
            await self._refresh(run)
        await self._uow.commit()
        return await self._runs.page(limit=limit, offset=offset), await self._runs.count()

    async def _load(self, run_id: str) -> Run:
        run = await self._runs.get(check_run_id(run_id))
        if run is None:
            raise NotFoundError("Run introuvable.")
        return run

    async def _refresh(self, run: Run) -> None:
        """Aligne le run sur l'état du workflow Hatchet. Sans réponse de Hatchet, l'état connu est gardé."""
        if run.status.is_terminal or not run.workflow_run_id:
            return
        try:
            state = await self._engine.get_state(run.workflow_run_id)
        except UpstreamError:
            return
        run.steps = steps_from_state(state)
        run.status = state.status
        if state.status.is_terminal:
            # Heure de fin de la dernière tâche, pas celle où l'écran a été rafraîchi.
            ended = [task.finished_at for task in state.tasks if task.finished_at]
            run.finished_at = max(ended) if ended else self._clock.now()
            failed = next((s for s in run.steps if s.state is StepState.FAILED), None)
            # Un run terminé peut garder la trace d'une tentative ratée puis rejouée.
            run.error = ""
            if state.status is RunStatus.FAILED:
                run.error = (failed.error if failed else "") or readable_error(state.error)
                told = recorded_error(await self._safe_json(f"{run.prefix}/error.json")) or recorded_error(
                    await self._activity.failure(run.id)
                )
                if told:
                    run.error = told
                    if failed:
                        failed.error = told
                elif not run.error:
                    run.error = UNKNOWN_CAUSE
            if state.status is RunStatus.COMPLETED:
                report = await self._store.get_json(f"{run.prefix}/report.json")
                if isinstance(report, dict):
                    run.commit_sha = str(report.get("commit_sha") or "")
                    run.summary = {
                        "totals": report.get("totals") or {},
                        "sections": len(report.get("sections") or []),
                        "context_mode": (report.get("context") or {}).get("mode", ""),
                        "review": report.get("review"),
                        "index": report.get("index"),
                    }
        await self._runs.update(run)

    async def _safe_json(self, key: str) -> Any:
        """Lecture facultative : un stockage en panne ne doit pas empêcher d'afficher le run."""
        try:
            return await self._store.get_json(key)
        except (UpstreamError, NotFoundError):
            return None

    async def _refresh_regenerations(self, run: Run) -> list[Regeneration]:
        regenerations = await self._regenerations.list_for_run(run.id)
        for item in regenerations:
            if item.status.is_terminal:
                continue
            try:
                state = await self._engine.get_state(item.workflow_run_id)
            except UpstreamError:
                continue
            item.status = state.status
            if state.status.is_terminal:
                item.finished_at = self._clock.now()
                errors = [t.error for t in state.tasks if t.error]
                item.error = readable_error(errors[0] if errors else state.error)
                if state.status is RunStatus.FAILED:
                    told = recorded_error(
                        await self._safe_json(f"{run.prefix}/errors/{item.workflow_run_id}.json")
                    ) or recorded_error(await self._activity.failure(run.id, item.workflow_run_id))
                    item.error = told or item.error or UNKNOWN_CAUSE
            await self._regenerations.update(item)
        return regenerations

    async def get(self, run_id: str) -> RunDetail:
        run = await self._load(run_id)
        await self._refresh(run)
        regenerations = await self._refresh_regenerations(run)
        await self._uow.commit()

        plan, keys = await asyncio.gather(
            self._store.get_json(f"{run.prefix}/plan.json"),
            self._store.list_keys(f"{run.prefix}/sections/"),
        )
        written = {
            key.rsplit("/", 1)[-1].removesuffix(".json")
            for key in keys
            if key.endswith(".json") and "/history/" not in key
        }
        sections: list[SectionProgress] = []
        context_mode, file_count = "", 0
        if isinstance(plan, dict):
            sections = [
                SectionProgress(id=s["id"], title=s["title"], written=s["id"] in written)
                for s in plan.get("sections") or []
            ]
            context_mode = str((plan.get("context") or {}).get("mode") or "")
            file_count = int((plan.get("overview") or {}).get("file_count") or 0)
        return RunDetail(
            run=run,
            steps=run.steps or initial_steps(),
            sections=sections,
            context_mode=context_mode,
            file_count=file_count,
            regenerations=regenerations,
        )

    async def spec(self, run_id: str) -> tuple[Run, str]:
        run = await self._load(run_id)
        text = await self._store.get_text(f"{run.prefix}/spec.md")
        if text is None:
            raise NotFoundError("La spec de ce run n'est pas encore assemblée.")
        return run, text

    async def report(self, run_id: str) -> dict[str, Any]:
        run = await self._load(run_id)
        report = await self._store.get_json(f"{run.prefix}/report.json")
        if not isinstance(report, dict):
            raise NotFoundError("Le rapport de ce run n'est pas encore disponible.")
        return report

    async def sections(self, run_id: str) -> list[SectionView]:
        """Sections déjà rédigées, dans l'ordre du template. Disponible pendant le run."""
        run = await self._load(run_id)
        plan = await self._store.get_json(f"{run.prefix}/plan.json")
        if not isinstance(plan, dict):
            return []

        async def load(section: dict[str, Any]) -> SectionView | None:
            base = f"{run.prefix}/sections/{section['id']}"
            meta, markdown = await asyncio.gather(
                self._store.get_json(f"{base}.json"), self._store.get_text(f"{base}.md")
            )
            if not isinstance(meta, dict) or markdown is None:
                return None
            return SectionView(
                id=section["id"],
                title=section["title"],
                instructions=section.get("instructions", ""),
                static_text=section.get("static_text", ""),
                markdown=markdown,
                version=int(meta.get("version", 1)),
                feedback=str(meta.get("feedback") or ""),
                model=str(meta.get("model") or ""),
                generated_at=str(meta.get("generated_at") or ""),
                tool_calls=int(meta.get("tool_calls") or 0),
                checks=meta.get("checks") or {},
                review=meta.get("review"),
                usage=meta.get("usage") or {},
            )

        loaded = await asyncio.gather(*(load(s) for s in plan.get("sections") or []))
        return [view for view in loaded if view is not None]

    async def section_history(self, run_id: str, section_id: str) -> list[SectionVersion]:
        run = await self._load(run_id)
        section_id = check_section_id(section_id)
        prefix = f"{run.prefix}/sections/history/{section_id}."
        versions: list[SectionVersion] = []
        for key in await self._store.list_keys(prefix):
            match = _HISTORY.search(key[len(prefix) - 1 :])
            if not match:
                continue
            markdown = await self._store.get_text(key)
            if markdown is None:
                continue
            number = int(match.group(2)) if match.group(2) else None
            label = f"Version {number}" if number else "Avant la relecture automatique"
            versions.append(SectionVersion(label=label, version=number, markdown=markdown))
        versions.sort(key=lambda v: (v.version is None, v.version or 0))
        return versions

    async def source_excerpt(self, run_id: str, path: str, first_line: int, last_line: int) -> SourceExcerpt:
        run = await self._load(run_id)
        path = check_source_path(path)
        first = max(1, first_line)
        last = max(first, last_line) if last_line else first + MAX_EXCERPT_LINES - 1
        last = min(last, first + MAX_EXCERPT_LINES - 1)
        source = await self._store.get_json(f"{run.prefix}/source.json")
        if not isinstance(source, dict) or not source.get("zip_key"):
            raise NotFoundError("Le dépôt de ce run n'est pas encore disponible.")
        return await self._archive.read_excerpt(str(source["zip_key"]), path, first, last)

    async def activity_feed(self, run_id: str) -> ActivityFeed:
        """Fil d'activité du run, après avoir vérifié que le run existe."""
        await self._load(run_id)
        return self._activity

    # -- chat d'affinage ---------------------------------------------------------
    #
    # La conversation appartient au worker (`chat/history.json` sur S3). L'API ne garde que le
    # tour en attente (`chat/pending.json`) : c'est ce qui interdit deux tours en même temps.

    async def _chat_state(self, run: Run) -> ChatView:
        history_key = f"{run.prefix}/chat/history.json"
        pending_key = f"{run.prefix}/chat/pending.json"
        history = await self._store.get_json(history_key)
        messages: list[dict[str, Any]] = (
            [m for m in (history or {}).get("messages", []) if isinstance(m, dict) and m.get("turn_id")]
            if isinstance(history, dict)
            else []
        )
        pending = await self._store.get_json(pending_key)
        if not isinstance(pending, dict) or not pending.get("turn_id"):
            return ChatView(messages=messages, pending_turn="")
        turn_id = str(pending["turn_id"])
        if any(m.get("role") == "assistant" and m["turn_id"] == turn_id for m in messages):
            await self._store.delete_prefix(pending_key)
            return ChatView(messages=messages, pending_turn="")
        if not any(m.get("role") == "user" and m["turn_id"] == turn_id for m in messages):
            messages.append(
                {
                    "id": f"{turn_id}-u",
                    "turn_id": turn_id,
                    "role": "user",
                    "text": str(pending.get("message", "")),
                    "comments": pending.get("comments") or [],
                    "author": str(pending.get("author", "")),
                    "at": str(pending.get("at", "")),
                }
            )
        try:
            state = await self._engine.get_state(str(pending.get("workflow_run_id", "")))
        except UpstreamError:
            return ChatView(messages=messages, pending_turn=turn_id)
        if not state.status.is_terminal:
            return ChatView(messages=messages, pending_turn=turn_id)
        # Le workflow s'est arrêté sans réponse (annulé, worker tombé) : le worker n'écrit plus,
        # l'API peut consigner l'échec dans la conversation.
        messages.append(
            {
                "id": f"{turn_id}-a",
                "turn_id": turn_id,
                "role": "assistant",
                "text": "",
                "status": "failed",
                "error": short_error(state.error) or "L'agent n'a pas pu répondre.",
                "at": self._clock.now().isoformat(timespec="seconds"),
            }
        )
        await self._store.put_text(
            history_key,
            json.dumps({"run_id": run.id, "messages": messages}, ensure_ascii=False),
            "application/json",
        )
        await self._store.delete_prefix(pending_key)
        return ChatView(messages=messages, pending_turn="")

    async def chat(self, run_id: str) -> ChatView:
        return await self._chat_state(await self._load(run_id))

    async def chat_send(
        self, actor: User, run_id: str, message: str, comments: list[PassageComment] | None = None
    ) -> ChatView:
        run = await self._load(run_id)
        message = check_chat_message(message, optional=bool(comments))
        plan = await self._store.get_json(f"{run.prefix}/plan.json")
        known = {s["id"] for s in (plan or {}).get("sections") or []} if isinstance(plan, dict) else set()
        notes = [c.as_dict() for c in check_passage_comments(comments or [], known)]
        await self._refresh(run)
        if run.status is not RunStatus.COMPLETED:
            raise ConflictError("L'agent ne peut affiner la spécification qu'une fois le run terminé.")
        if any(not item.status.is_terminal for item in await self._refresh_regenerations(run)):
            raise ConflictError("Une régénération est en cours : attendez sa fin avant d'écrire à l'agent.")
        if (await self._chat_state(run)).pending_turn:
            raise ConflictError("L'agent répond déjà à un message sur ce run.")
        turn_id = self._tokens.new_id()
        workflow_run_id = await self._engine.start_chat(
            run_id=run.id,
            turn_id=turn_id,
            message=message,
            author=actor.display_name,
            comments=notes,
            user=actor.email,
        )
        pending = {
            "turn_id": turn_id,
            "workflow_run_id": workflow_run_id,
            "message": message,
            "comments": notes,
            "author": actor.display_name,
            "at": self._clock.now().isoformat(timespec="seconds"),
        }
        await self._store.put_text(
            f"{run.prefix}/chat/pending.json", json.dumps(pending, ensure_ascii=False), "application/json"
        )
        return await self._chat_state(run)

    async def traces(self, run_id: str) -> TraceSummary | None:
        run = await self._load(run_id)
        return await self._traces.run_summary(run.id)

    # -- actions ----------------------------------------------------------------

    async def regenerate(self, actor: User, run_id: str, section_id: str, feedback: str) -> Regeneration:
        run = await self._load(run_id)
        section_id = check_section_id(section_id)
        feedback = check_feedback(feedback)
        await self._refresh(run)
        if run.status is not RunStatus.COMPLETED:
            raise ConflictError("Une section ne peut être régénérée qu'une fois le run terminé.")
        regenerations = await self._refresh_regenerations(run)
        if any(not item.status.is_terminal for item in regenerations):
            # L'assemblage réécrit toute la spec : deux régénérations en parallèle se marcheraient dessus.
            raise ConflictError("Une régénération est déjà en cours sur ce run.")
        if (await self._chat_state(run)).pending_turn:
            raise ConflictError("L'agent du chat modifie peut-être la spécification : attendez sa réponse.")
        plan = await self._store.get_json(f"{run.prefix}/plan.json")
        known = {s["id"] for s in (plan or {}).get("sections") or []} if isinstance(plan, dict) else set()
        if section_id not in known:
            raise NotFoundError("Section inconnue pour ce run.")

        workflow_run_id = await self._engine.start_regeneration(
            run_id=run.id, section_id=section_id, feedback=feedback, user=actor.email
        )
        regeneration = Regeneration(
            id=self._tokens.new_id(),
            run_id=run.id,
            section_id=section_id,
            feedback=feedback,
            status=RunStatus.QUEUED,
            workflow_run_id=workflow_run_id,
            error="",
            created_by=actor.id,
            created_at=self._clock.now(),
        )
        await self._regenerations.add(regeneration)
        await self._uow.commit()
        return regeneration

    async def cancel(self, actor: User, run_id: str) -> Run:
        run = await self._load(run_id)
        self._check_owner(actor, run)
        await self._refresh(run)
        if run.status.is_terminal:
            raise ConflictError("Ce run est déjà terminé.")
        await self._engine.cancel(run.workflow_run_id)
        run.status = RunStatus.CANCELLED
        run.finished_at = self._clock.now()
        for step in run.steps:
            if step.state in (StepState.PENDING, StepState.RUNNING):
                step.state = StepState.CANCELLED
        await self._runs.update(run)
        await self._uow.commit()
        return run

    async def retry(self, actor: User, run_id: str) -> Run:
        """Relance un run échoué ou annulé. Les sections déjà rédigées sont gardées par le worker."""
        run = await self._load(run_id)
        self._check_owner(actor, run)
        await self._refresh(run)
        if run.status not in (RunStatus.FAILED, RunStatus.CANCELLED):
            raise ConflictError("Seul un run échoué ou annulé peut être relancé.")
        template_key = f"{run.prefix}/template.md"
        if not await self._store.exists(template_key):
            raise ConflictError("Le template de ce run n'existe plus : lancez un nouveau run.")
        if run.source_zip_key and not await self._store.exists(run.source_zip_key):
            raise ConflictError("L'archive du dépôt n'existe plus : lancez un nouveau run.")
        await self._store.delete(f"{run.prefix}/error.json")
        await self._activity.forget_failure(run.id)
        run.workflow_run_id = await self._engine.start_generation(
            run_id=run.id,
            template_key=template_key,
            repo=run.repo,
            ref=run.ref,
            source_zip_key=run.source_zip_key,
            language=run.language,
            user=actor.email,
            resume=True,
        )
        run.status = RunStatus.QUEUED
        run.error = ""
        run.finished_at = None
        run.steps = initial_steps()
        await self._runs.update(run)
        await self._uow.commit()
        return run

    async def delete(self, actor: User, run_id: str) -> None:
        run = await self._load(run_id)
        self._check_owner(actor, run)
        await self._refresh(run)
        if not run.status.is_terminal:
            raise ConflictError("Annulez le run avant de le supprimer.")
        await self._store.delete_prefix(f"{run.prefix}/")
        await self._activity.delete(run.id)
        await self._runs.delete(run.id)
        await self._uow.commit()

    @staticmethod
    def _check_owner(actor: User, run: Run) -> None:
        if not actor.is_admin and run.created_by != actor.id:
            raise PermissionDeniedError("Seuls l'auteur du run et les administrateurs peuvent faire cela.")
