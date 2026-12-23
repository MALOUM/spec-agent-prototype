import re

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from spec_api.application.auth import AuthContext
from spec_api.application.po import BacklogUseCases
from spec_api.domain.apps import PO
from spec_api.presentation.access import app_access
from spec_api.presentation.schemas import (
    BacklogCreateIn,
    BacklogOut,
    BacklogPushIn,
    BacklogPushOut,
    BacklogRefineIn,
    BacklogSaveIn,
    BacklogSummaryOut,
)

router = APIRouter(
    prefix="/po", tags=["agent-po"], route_class=DishkaRoute, dependencies=[Depends(app_access(PO))]
)

_FILENAME = re.compile(r"[^\w.\- ]+")


@router.get("/backlogs")
async def list_backlogs(
    context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> list[BacklogSummaryOut]:
    authors = await backlogs.author_names()
    return [BacklogSummaryOut.of(backlog, authors) for backlog in await backlogs.all()]


@router.post("/backlogs", status_code=201)
async def create_backlog(
    body: BacklogCreateIn, context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> BacklogSummaryOut:
    """Charge un document (texte ou Markdown) et lance l'agent qui en tire epics et user stories."""
    backlog = await backlogs.create(
        context.user,
        title=body.title,
        document_name=body.document_name,
        content=body.content,
        language=body.language,
    )
    return BacklogSummaryOut.of(backlog, {context.user.id: context.user.display_name})


@router.get("/backlogs/{backlog_id}")
async def get_backlog(
    backlog_id: str, context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> BacklogOut:
    return BacklogOut.of_view(await backlogs.get(backlog_id), await backlogs.author_names())


@router.put("/backlogs/{backlog_id}")
async def save_backlog(
    backlog_id: str,
    body: BacklogSaveIn,
    context: FromDishka[AuthContext],
    backlogs: FromDishka[BacklogUseCases],
) -> BacklogOut:
    await backlogs.save(
        backlog_id,
        title=body.title,
        epics=[epic.model_dump() for epic in body.epics],
        version=body.version,
    )
    return BacklogOut.of_view(await backlogs.get(backlog_id), await backlogs.author_names())


@router.post("/backlogs/{backlog_id}/retry")
async def retry_backlog(
    backlog_id: str, context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> BacklogSummaryOut:
    backlog = await backlogs.retry(context.user, backlog_id)
    return BacklogSummaryOut.of(backlog, await backlogs.author_names())


@router.post("/backlogs/{backlog_id}/refine", status_code=202)
async def refine_backlog(
    backlog_id: str,
    body: BacklogRefineIn,
    context: FromDishka[AuthContext],
    backlogs: FromDishka[BacklogUseCases],
) -> BacklogOut:
    await backlogs.refine(
        context.user,
        backlog_id,
        scope=body.scope,
        epic_id=body.epic_id,
        story_id=body.story_id,
        instruction=body.instruction,
    )
    return BacklogOut.of_view(await backlogs.get(backlog_id), await backlogs.author_names())


@router.post("/backlogs/{backlog_id}/push")
async def push_backlog(
    backlog_id: str,
    body: BacklogPushIn,
    context: FromDishka[AuthContext],
    backlogs: FromDishka[BacklogUseCases],
) -> BacklogPushOut:
    """Crée ou met à jour dans Jira les epics et les stories (tout le backlog, ou un seul epic)."""
    backlog, report = await backlogs.push(backlog_id, project_key=body.project_key, epic_id=body.epic_id)
    return BacklogPushOut.of(backlog, report, await backlogs.author_names())


@router.get("/backlogs/{backlog_id}/document", response_class=PlainTextResponse)
async def backlog_document(
    backlog_id: str, context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> PlainTextResponse:
    backlog, text = await backlogs.document(backlog_id)
    name = _FILENAME.sub("_", backlog.document_name).strip() or "document.md"
    return PlainTextResponse(
        text,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.delete("/backlogs/{backlog_id}", status_code=204)
async def delete_backlog(
    backlog_id: str, context: FromDishka[AuthContext], backlogs: FromDishka[BacklogUseCases]
) -> None:
    await backlogs.delete(backlog_id)
