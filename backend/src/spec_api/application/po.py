"""Cas d'usage de l'Agent PO : charger un document, relire et modifier le backlog, l'envoyer dans Jira."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from spec_api.domain.errors import ConflictError, InvalidInputError, NotFoundError, UpstreamError
from spec_api.domain.jira import (
    IssueDraft,
    IssueRef,
    JiraError,
    JiraIssueGoneError,
    check_project_key,
    pick_epic_type,
    pick_story_type,
)
from spec_api.domain.po import (
    JIRA_LABEL,
    REFINE_SCOPES,
    Backlog,
    BacklogStatus,
    apply_refinement,
    check_backlog_id,
    check_document,
    check_instruction,
    check_language,
    check_title,
    clean_epics,
    content_hash,
    epic_description,
    find_epic,
    keep_jira_links,
    outline,
    story_description,
)
from spec_api.domain.runs import RunStatus
from spec_api.domain.users import User

from .ports import (
    ArtifactStore,
    BacklogRepository,
    Clock,
    JiraGateway,
    TokenService,
    UnitOfWork,
    UserRepository,
    WorkflowEngine,
)
from .runs import UNKNOWN_CAUSE, readable_error, recorded_error

MAX_LISTED = 200
MAX_REFRESH = 20


@dataclass(frozen=True)
class Progress:
    """Où en est la génération : découpage en epics, puis stories epic par epic."""

    phase: str = ""
    done: int = 0
    total: int = 0


@dataclass(frozen=True)
class BacklogView:
    backlog: Backlog
    progress: Progress = field(default_factory=Progress)


@dataclass(frozen=True)
class PushError:
    id: str
    title: str
    message: str


@dataclass
class PushReport:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    errors: list[PushError] = field(default_factory=list)


class BacklogUseCases:
    def __init__(
        self,
        backlogs: BacklogRepository,
        users: UserRepository,
        engine: WorkflowEngine,
        store: ArtifactStore,
        jira: JiraGateway,
        tokens: TokenService,
        clock: Clock,
        uow: UnitOfWork,
    ) -> None:
        self._backlogs = backlogs
        self._users = users
        self._engine = engine
        self._store = store
        self._jira = jira
        self._tokens = tokens
        self._clock = clock
        self._uow = uow

    async def author_names(self) -> dict[str, str]:
        return {user.id: user.display_name for user in await self._users.all()}

    # -- création ---------------------------------------------------------------

    async def create(
        self, actor: User, *, title: str, document_name: str, content: str, language: str
    ) -> Backlog:
        content = check_document(content)
        now = self._clock.now()
        backlog = Backlog(
            id=self._tokens.new_id(),
            title=check_title(title),
            document_name=" ".join(document_name.split())[:200],
            document_chars=len(content),
            language=check_language(language),
            status=BacklogStatus.GENERATING,
            workflow_run_id="",
            error="",
            created_by=actor.id,
            created_at=now,
            updated_at=now,
        )
        await self._store.put_text(f"{backlog.prefix}/document.md", content)
        backlog.workflow_run_id = await self._engine.start_backlog(
            backlog_id=backlog.id, language=backlog.language, user=actor.email
        )
        await self._backlogs.add(backlog)
        await self._uow.commit()
        return backlog

    async def retry(self, actor: User, backlog_id: str) -> Backlog:
        """Relance la génération d'un backlog en échec, à partir du document déjà chargé."""
        backlog = await self._load(backlog_id)
        if backlog.status is not BacklogStatus.FAILED:
            raise ConflictError("Seul un backlog en échec peut être relancé.")
        await self._store.delete(f"{backlog.prefix}/error.json")
        await self._store.delete(f"{backlog.prefix}/progress.json")
        backlog.workflow_run_id = await self._engine.start_backlog(
            backlog_id=backlog.id, language=backlog.language, user=actor.email
        )
        backlog.status, backlog.error = BacklogStatus.GENERATING, ""
        await self._save(backlog)
        return backlog

    # -- lecture ----------------------------------------------------------------

    async def _load(self, backlog_id: str) -> Backlog:
        backlog = await self._backlogs.get(check_backlog_id(backlog_id))
        if backlog is None:
            raise NotFoundError("Backlog introuvable.")
        return backlog

    async def _save(self, backlog: Backlog, expected_version: int | None = None) -> None:
        backlog.updated_at = self._clock.now()
        if not await self._backlogs.update(backlog, expected_version):
            raise ConflictError(
                "Ce backlog a été modifié entre-temps (par l'agent ou par une autre personne). "
                "Rechargez la page avant de continuer."
            )
        await self._uow.commit()

    async def _json(self, key: str) -> Any:
        try:
            return await self._store.get_json(key)
        except (UpstreamError, NotFoundError):
            return None

    async def _failure(self, key: str, state_error: str) -> str:
        return recorded_error(await self._json(key)) or readable_error(state_error) or UNKNOWN_CAUSE

    async def _refresh(self, backlog: Backlog) -> bool:
        """Aligne le backlog sur le travail du worker. Vrai si quelque chose a changé."""
        if backlog.status is BacklogStatus.GENERATING and backlog.workflow_run_id:
            try:
                state = await self._engine.get_state(backlog.workflow_run_id)
            except UpstreamError:
                return False
            if state.status is RunStatus.COMPLETED:
                result = await self._json(f"{backlog.prefix}/backlog.json")
                if not isinstance(result, dict):
                    return False  # le stockage n'a pas répondu : on réessaiera au prochain affichage
                backlog.epics = clean_epics(result.get("epics") or [])
                backlog.meta = {
                    "model": str(result.get("model") or ""),
                    "document_truncated": bool(result.get("document_truncated")),
                    "usage": result.get("usage") if isinstance(result.get("usage"), dict) else {},
                }
                backlog.status, backlog.error = BacklogStatus.READY, ""
                backlog.version += 1
                return True
            if state.status.is_terminal:
                errors = [task.error for task in state.tasks if task.error]
                backlog.status = BacklogStatus.FAILED
                backlog.error = await self._failure(
                    f"{backlog.prefix}/error.json", errors[0] if errors else state.error
                )
                return True
            return False
        if backlog.refining and backlog.refine:
            return await self._refresh_refinement(backlog, backlog.refine)
        return False

    async def _refresh_refinement(self, backlog: Backlog, refine: dict[str, Any]) -> bool:
        turn = str(refine.get("turn_id") or "")
        try:
            state = await self._engine.get_state(str(refine.get("workflow_run_id") or ""))
        except UpstreamError:
            return False
        if not state.status.is_terminal:
            return False
        base = f"{backlog.prefix}/refine/{turn}"
        if state.status is RunStatus.COMPLETED:
            result = await self._json(f"{base}.json")
            if not isinstance(result, dict):
                return False
            try:
                backlog.epics, changed = apply_refinement(backlog.epics, result)
            except (ConflictError, InvalidInputError) as exc:
                backlog.refine = {**refine, "status": "failed", "error": exc.message}
            else:
                backlog.refine = {**refine, "status": "done", "changed": changed}
        else:
            errors = [task.error for task in state.tasks if task.error]
            message = await self._failure(f"{base}.error.json", errors[0] if errors else state.error)
            backlog.refine = {**refine, "status": "failed", "error": message}
        backlog.version += 1
        return True

    async def all(self) -> list[Backlog]:
        backlogs = await self._backlogs.all(MAX_LISTED)
        changed = False
        for backlog in [b for b in backlogs if b.status is BacklogStatus.GENERATING][:MAX_REFRESH]:
            if await self._refresh(backlog):
                backlog.updated_at = self._clock.now()
                changed = await self._backlogs.update(backlog) or changed
        if changed:
            await self._uow.commit()
        return backlogs

    async def get(self, backlog_id: str) -> BacklogView:
        backlog = await self._load(backlog_id)
        if await self._refresh(backlog):
            await self._save(backlog)
        progress = Progress()
        if backlog.status is BacklogStatus.GENERATING:
            raw = await self._json(f"{backlog.prefix}/progress.json")
            if isinstance(raw, dict):
                progress = Progress(
                    phase=str(raw.get("phase") or ""),
                    done=int(raw.get("done") or 0),
                    total=int(raw.get("total") or 0),
                )
        return BacklogView(backlog=backlog, progress=progress)

    async def document(self, backlog_id: str) -> tuple[Backlog, str]:
        backlog = await self._load(backlog_id)
        text = await self._store.get_text(f"{backlog.prefix}/document.md")
        if text is None:
            raise NotFoundError("Le document de ce backlog n'est plus disponible.")
        return backlog, text

    # -- modification -------------------------------------------------------------

    def _editable(self, backlog: Backlog) -> None:
        if backlog.status is not BacklogStatus.READY:
            raise ConflictError("Ce backlog n'est pas encore prêt.")
        if backlog.refining:
            raise ConflictError("L'agent affine ce backlog : attendez qu'il ait terminé.")

    async def save(
        self, backlog_id: str, *, title: str, epics: list[dict[str, Any]], version: int
    ) -> Backlog:
        """Enregistre le backlog tel que l'écran l'a modifié. Les tickets Jira déjà créés restent liés."""
        backlog = await self._load(backlog_id)
        self._editable(backlog)
        backlog.title = check_title(title)
        backlog.epics = keep_jira_links(clean_epics(epics), backlog.epics)
        backlog.version = version + 1
        await self._save(backlog, expected_version=version)
        return backlog

    async def refine(
        self, actor: User, backlog_id: str, *, scope: str, epic_id: str, story_id: str, instruction: str
    ) -> Backlog:
        """Confie à l'agent l'affinage d'une story ou d'un epic, ou l'ajout d'un epic."""
        backlog = await self._load(backlog_id)
        self._editable(backlog)
        if scope not in REFINE_SCOPES:
            raise InvalidInputError("Portée d'affinage inconnue.")
        instruction = check_instruction(instruction)
        epic = find_epic(backlog.epics, epic_id) if scope != "new_epic" else None
        if scope != "new_epic" and epic is None:
            raise NotFoundError("Epic introuvable dans ce backlog. Enregistrez vos modifications d'abord.")
        if scope == "story" and not any(s["id"] == story_id for s in (epic or {}).get("stories", [])):
            raise NotFoundError("Story introuvable dans ce backlog. Enregistrez vos modifications d'abord.")

        turn_id = self._tokens.new_id()
        request = {
            "scope": scope,
            "instruction": instruction,
            "language": backlog.language,
            "outline": outline(backlog.epics),
            # Sans les liens Jira : l'agent n'a pas à les connaître, et ne peut pas les modifier.
            "epic": find_epic(clean_epics(backlog.epics), epic_id) if epic else None,
            "story_id": story_id if scope == "story" else "",
        }
        await self._store.put_text(
            f"{backlog.prefix}/refine/{turn_id}.request.json", _dump(request), "application/json"
        )
        workflow_run_id = await self._engine.start_backlog_refine(
            backlog_id=backlog.id, turn_id=turn_id, user=actor.email
        )
        expected = backlog.version
        backlog.refine = {
            "status": "running",
            "turn_id": turn_id,
            "workflow_run_id": workflow_run_id,
            "scope": scope,
            "epic_id": epic_id if epic else "",
            "story_id": request["story_id"],
            "instruction": instruction,
        }
        backlog.version += 1
        await self._save(backlog, expected_version=expected)
        return backlog

    async def delete(self, backlog_id: str) -> None:
        """Supprime le backlog et son document. Les tickets déjà créés dans Jira ne sont pas touchés."""
        backlog = await self._load(backlog_id)
        await self._store.delete_prefix(f"{backlog.prefix}/")
        await self._backlogs.delete(backlog.id)
        await self._uow.commit()

    # -- envoi dans Jira ------------------------------------------------------------

    async def push(
        self, backlog_id: str, *, project_key: str, epic_id: str = ""
    ) -> tuple[Backlog, PushReport]:
        """Crée ou met à jour les tickets Jira du backlog (ou d'un seul epic et de ses stories).

        Un ticket déjà créé et inchangé n'est pas renvoyé ; un ticket supprimé dans Jira est recréé.
        Les clés sont enregistrées epic par epic : une erreur en cours de route ne perd pas ce qui
        est déjà créé, et relancer l'envoi ne crée pas de doublon.
        """
        backlog = await self._load(backlog_id)
        self._editable(backlog)
        project = check_project_key(project_key)
        if backlog.jira_project_key and backlog.jira_project_key != project and backlog.pushed_count:
            raise ConflictError(
                f"Ce backlog est déjà envoyé dans le projet {backlog.jira_project_key} : "
                "il ne peut pas être réparti sur deux projets."
            )
        epics = [e for e in backlog.epics if not epic_id or e["id"] == epic_id]
        if epic_id and not epics:
            raise NotFoundError("Epic introuvable dans ce backlog.")

        types = await self._jira.issue_types(project)
        epic_type, story_type = pick_epic_type(types), pick_story_type(types)
        if epic_type is None or story_type is None:
            missing = "Epic" if epic_type is None else "Story"
            raise JiraError(
                f"Le projet {project} n'a pas de type de ticket « {missing} ». "
                "Activez-le dans les réglages du projet Jira, ou choisissez un autre projet."
            )

        report = PushReport()
        backlog.jira_project_key = project
        for epic in epics:
            draft = IssueDraft(
                project, epic_type.id, epic["title"], epic_description(epic), labels=(JIRA_LABEL,)
            )
            if await self._push_item(epic, draft, report):
                for story in epic["stories"]:
                    story_draft = IssueDraft(
                        project,
                        story_type.id,
                        story["title"],
                        story_description(story),
                        parent_key=epic["jira"]["key"],
                        labels=(JIRA_LABEL,),
                    )
                    await self._push_item(story, story_draft, report)
            expected = backlog.version
            backlog.version += 1
            await self._save(backlog, expected_version=expected)
        return backlog, report

    async def _push_item(self, item: dict[str, Any], draft: IssueDraft, report: PushReport) -> bool:
        """Envoie un epic ou une story. Faux si Jira l'a refusé (l'erreur est notée dans le rapport)."""
        digest = content_hash(draft.summary, draft.description)
        linked = item.get("jira")
        try:
            if linked and linked.get("hash") == digest and linked.get("parent", "") == draft.parent_key:
                report.unchanged += 1
                return True
            ref: IssueRef | None = None
            if linked:
                try:
                    ref = await self._jira.update_issue(str(linked["key"]), draft)
                    report.updated += 1
                except JiraIssueGoneError:
                    ref = None
            if ref is None:
                ref = await self._jira.create_issue(draft)
                report.created += 1
        except JiraError as exc:
            report.errors.append(PushError(id=item["id"], title=item["title"], message=exc.message))
            return False
        item["jira"] = {
            "key": ref.key,
            "url": ref.url,
            "hash": digest,
            "parent": draft.parent_key,
            "pushed_at": self._clock.now().isoformat(timespec="seconds"),
        }
        return True


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)
