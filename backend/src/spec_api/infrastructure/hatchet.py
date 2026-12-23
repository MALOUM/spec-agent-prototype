"""Adaptateur Hatchet : déclenche les workflows du worker et lit leur état.

L'API ne partage aucun code avec le worker. Le contrat tient aux noms des workflows et à la forme de
leurs entrées (`GenerateSpecInput`, `SectionInput`, `ChatInput`, `BacklogInput`, `BacklogRefineInput`
dans `spec_agent.workflows`).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from spec_api.application.ports import WorkflowState, WorkflowTask
from spec_api.domain.errors import UpstreamError
from spec_api.domain.runs import RunStatus

GENERATE_WORKFLOW = "generate-spec"
REGENERATE_WORKFLOW = "regenerate-section"
CHAT_WORKFLOW = "chat-turn"
QA_EXTRACT_WORKFLOW = "qa-extract"
QA_REFINE_WORKFLOW = "qa-refine"
QA_GENERATE_WORKFLOW = "qa-generate"
PO_BACKLOG_WORKFLOW = "po-backlog"
PO_REFINE_WORKFLOW = "po-refine"

_STATUSES = {
    "QUEUED": RunStatus.QUEUED,
    "RUNNING": RunStatus.RUNNING,
    "COMPLETED": RunStatus.COMPLETED,
    "FAILED": RunStatus.FAILED,
    "CANCELLED": RunStatus.CANCELLED,
}


def _status(value: Any) -> RunStatus:
    name = str(getattr(value, "value", value) or "").upper()
    return _STATUSES.get(name, RunStatus.QUEUED)


def task_name(task: Any) -> str:
    """`generate-spec:write_sections` -> `write_sections`."""
    action = str(getattr(task, "action_id", "") or "")
    if ":" in action:
        return action.rsplit(":", 1)[-1]
    return str(getattr(task, "display_name", "") or "").rsplit("-", 1)[0]


def _worker_is_active(worker: Any) -> bool:
    status = str(getattr(getattr(worker, "status", ""), "value", getattr(worker, "status", "")) or "").upper()
    return status == "ACTIVE"


class HatchetWorkflowEngine:
    def __init__(self, *, token: str, token_file: str) -> None:
        self._token = token
        self._token_file = token_file
        self._client: Any = None
        self._lock = asyncio.Lock()

    def _read_token_file(self) -> str:
        path = Path(self._token_file) if self._token_file else None
        return path.read_text().strip() if path and path.is_file() else ""

    async def _hatchet(self) -> Any:
        """Client créé au premier appel : l'API démarre même si Hatchet n'est pas encore prêt."""
        async with self._lock:
            if self._client is None:
                token = self._token or await asyncio.to_thread(self._read_token_file)
                if not token:
                    raise UpstreamError("Jeton Hatchet indisponible : l'orchestrateur n'est pas encore prêt.")
                from hatchet_sdk import ClientConfig, Hatchet

                self._client = await asyncio.to_thread(lambda: Hatchet(config=ClientConfig(token=token)))
            return self._client

    async def _create(self, workflow: str, payload: dict[str, Any], metadata: dict[str, str]) -> str:
        hatchet = await self._hatchet()
        try:
            details = await hatchet.runs.aio_create(workflow, payload, additional_metadata=metadata)
        except Exception as exc:
            raise UpstreamError(f"Hatchet n'a pas accepté le lancement : {type(exc).__name__}") from exc
        return str(details.run.metadata.id)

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
    ) -> str:
        payload = {
            "run_id": run_id,
            "template_key": template_key,
            "repo": repo,
            "ref": ref,
            "source_zip_key": source_zip_key,
            "language": language,
            "user": user,
            "resume": resume,
        }
        return await self._create(GENERATE_WORKFLOW, payload, {"run_id": run_id})

    async def start_regeneration(self, *, run_id: str, section_id: str, feedback: str, user: str) -> str:
        payload = {"run_id": run_id, "section_id": section_id, "feedback": feedback, "user": user}
        return await self._create(REGENERATE_WORKFLOW, payload, {"run_id": run_id, "section_id": section_id})

    async def start_chat(
        self,
        *,
        run_id: str,
        turn_id: str,
        message: str,
        author: str,
        comments: list[dict[str, str]],
        user: str,
    ) -> str:
        payload = {
            "run_id": run_id,
            "turn_id": turn_id,
            "message": message,
            "author": author,
            "comments": comments,
            "user": user,
        }
        return await self._create(CHAT_WORKFLOW, payload, {"run_id": run_id, "turn_id": turn_id})

    async def start_qa_extract(
        self, *, campaign_id: str, documents: list[dict[str, str]], language: str, user: str
    ) -> str:
        payload = {"campaign_id": campaign_id, "documents": documents, "language": language, "user": user}
        return await self._create(QA_EXTRACT_WORKFLOW, payload, {"campaign_id": campaign_id})

    async def start_qa_refine(
        self,
        *,
        campaign_id: str,
        operation_id: str,
        documents: list[dict[str, str]],
        language: str,
        user: str,
    ) -> str:
        payload = {
            "campaign_id": campaign_id,
            "operation_id": operation_id,
            "documents": documents,
            "language": language,
            "user": user,
        }
        return await self._create(QA_REFINE_WORKFLOW, payload, {"campaign_id": campaign_id})

    async def start_qa_generate(
        self,
        *,
        campaign_id: str,
        operation_id: str,
        requirement_ids: list[str],
        language: str,
        instructions: str,
        user: str,
    ) -> str:
        payload = {
            "campaign_id": campaign_id,
            "operation_id": operation_id,
            "requirement_ids": requirement_ids,
            "language": language,
            "instructions": instructions,
            "user": user,
        }
        return await self._create(QA_GENERATE_WORKFLOW, payload, {"campaign_id": campaign_id})

    async def start_backlog(self, *, backlog_id: str, language: str, user: str) -> str:
        payload = {"backlog_id": backlog_id, "language": language, "user": user}
        return await self._create(PO_BACKLOG_WORKFLOW, payload, {"backlog_id": backlog_id})

    async def start_backlog_refine(self, *, backlog_id: str, turn_id: str, user: str) -> str:
        payload = {"backlog_id": backlog_id, "turn_id": turn_id, "user": user}
        return await self._create(PO_REFINE_WORKFLOW, payload, {"backlog_id": backlog_id, "turn_id": turn_id})

    async def get_state(self, workflow_run_id: str) -> WorkflowState:
        hatchet = await self._hatchet()
        try:
            details = await hatchet.runs.aio_get(workflow_run_id)
        except Exception as exc:
            raise UpstreamError(f"Hatchet ne répond pas : {type(exc).__name__}") from exc
        tasks = [
            WorkflowTask(
                name=task_name(task),
                status=_status(task.status),
                error=str(task.error_message or ""),
                started_at=task.started_at,
                finished_at=task.finished_at,
            )
            for task in details.tasks or []
        ]
        return WorkflowState(
            status=_status(details.run.status), tasks=tasks, error=str(details.run.error_message or "")
        )

    async def active_workers(self) -> int:
        hatchet = await self._hatchet()
        try:
            listing = await hatchet.workers.aio_list()
        except Exception as exc:
            raise UpstreamError(f"Hatchet ne répond pas : {type(exc).__name__}") from exc
        return sum(1 for worker in listing or [] if _worker_is_active(worker))

    async def cancel(self, workflow_run_id: str) -> None:
        hatchet = await self._hatchet()
        try:
            await hatchet.runs.aio_cancel(workflow_run_id)
        except Exception as exc:
            raise UpstreamError(f"Hatchet n'a pas pu annuler le run : {type(exc).__name__}") from exc
