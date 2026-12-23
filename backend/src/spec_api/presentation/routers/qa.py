import re
import tempfile
from pathlib import Path
from typing import Annotated, Any

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse

from spec_api.application.auth import AuthContext
from spec_api.application.qa import QaUseCases
from spec_api.domain.apps import QA
from spec_api.domain.errors import InvalidInputError
from spec_api.infrastructure.observability import QA_CAMPAIGNS, QA_GENERATIONS, QA_PUSHES
from spec_api.infrastructure.settings import Settings
from spec_api.presentation.access import app_access
from spec_api.presentation.qa_schemas import (
    CampaignCreateIn,
    CampaignDetailOut,
    CampaignListOut,
    CampaignOut,
    GenerateIn,
    OperationOut,
    PushIn,
    RefineIn,
    ScenarioCreateIn,
    ScenarioUpdateIn,
    UploadedDocumentOut,
    XrayStatusOut,
)
from spec_api.presentation.routers.runs import _CURSOR, _FILENAME, _activity_stream

router = APIRouter(prefix="/qa", tags=["qa"], route_class=DishkaRoute, dependencies=[Depends(app_access(QA))])


@router.put("/uploads/document", status_code=201)
async def upload_document(
    request: Request,
    filename: Annotated[str, Query(max_length=200)],
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
    settings: FromDishka[Settings],
) -> UploadedDocumentOut:
    """Dépose une spécification ou un document de contexte. Le corps de la requête est le fichier."""
    limit = settings.max_document_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise InvalidInputError(f"Document trop volumineux (plus de {settings.max_document_mb} Mo).")
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    size = 0
    with tempfile.NamedTemporaryFile(dir=settings.cache_dir) as buffer:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise InvalidInputError(f"Document trop volumineux (plus de {settings.max_document_mb} Mo).")
            buffer.write(chunk)
        buffer.flush()
        if size == 0:
            raise InvalidInputError("Fichier vide.")
        clean = _FILENAME.sub("_", Path(filename).name).strip() or "document.md"
        upload = await qa.store_upload(context.user, Path(buffer.name), clean, size)
    return UploadedDocumentOut.of(upload)


@router.get("/xray")
async def xray_status(
    context: FromDishka[AuthContext], qa: FromDishka[QaUseCases], settings: FromDishka[Settings]
) -> XrayStatusOut:
    return XrayStatusOut.of(qa.xray_status(settings.jira_project_key))


@router.get("/campaigns")
async def list_campaigns(
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CampaignListOut:
    items, total = await qa.page(limit=limit, offset=offset)
    authors = await qa.author_names()
    return CampaignListOut(items=[CampaignOut.of(item, authors) for item in items], total=total)


@router.post("/campaigns", status_code=201)
async def create_campaign(
    body: CampaignCreateIn, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> CampaignOut:
    campaign = await qa.create(
        context.user,
        name=body.name,
        language=body.language,
        spec=body.spec.ref(),
        context=[item.ref() for item in body.context],
    )
    QA_CAMPAIGNS.inc()
    return CampaignOut.of(campaign, {context.user.id: context.user.display_name})


@router.get("/campaigns/{campaign_id}")
async def get_campaign(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> CampaignDetailOut:
    return CampaignDetailOut.of_detail(await qa.get(campaign_id), await qa.author_names())


@router.post("/campaigns/{campaign_id}/cancel")
async def cancel_campaign(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> CampaignOut:
    return CampaignOut.of(await qa.cancel(context.user, campaign_id), await qa.author_names())


@router.delete("/campaigns/{campaign_id}", status_code=204)
async def delete_campaign(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> None:
    await qa.delete(context.user, campaign_id)


@router.get("/campaigns/{campaign_id}/requirements")
async def get_requirements(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> list[dict[str, Any]]:
    return await qa.requirements(campaign_id)


@router.post("/campaigns/{campaign_id}/refine", status_code=202)
async def refine_requirements(
    campaign_id: str, body: RefineIn, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> OperationOut:
    """Ajoute des documents de contexte et fait affiner les exigences par l'agent."""
    operation = await qa.refine(context.user, campaign_id, [item.ref() for item in body.context])
    return OperationOut.of(operation, {context.user.id: context.user.display_name})


@router.get("/campaigns/{campaign_id}/documents/{document_id}")
async def get_document(
    campaign_id: str, document_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> dict[str, Any]:
    return await qa.document_sections(campaign_id, document_id)


@router.post("/campaigns/{campaign_id}/generate", status_code=202)
async def generate_tests(
    campaign_id: str, body: GenerateIn, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> OperationOut:
    """Étape 2 : l'agent écrit les cas de test des exigences sélectionnées."""
    operation = await qa.generate(context.user, campaign_id, body.requirement_ids, body.instructions)
    QA_GENERATIONS.inc()
    return OperationOut.of(operation, {context.user.id: context.user.display_name})


@router.get("/campaigns/{campaign_id}/tests")
async def get_tests(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> list[dict[str, Any]]:
    return await qa.tests(campaign_id)


@router.post("/campaigns/{campaign_id}/tests/{requirement_id}/scenarios", status_code=201)
async def add_scenario(
    campaign_id: str,
    requirement_id: str,
    body: ScenarioCreateIn,
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
) -> dict[str, Any]:
    return await qa.add_scenario(campaign_id, requirement_id, body.gherkin)


@router.patch("/campaigns/{campaign_id}/tests/{requirement_id}/scenarios/{scenario_id}")
async def update_scenario(
    campaign_id: str,
    requirement_id: str,
    scenario_id: str,
    body: ScenarioUpdateIn,
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
) -> dict[str, Any]:
    return await qa.update_scenario(
        campaign_id, requirement_id, scenario_id, gherkin=body.gherkin, included=body.included
    )


@router.delete("/campaigns/{campaign_id}/tests/{requirement_id}/scenarios/{scenario_id}")
async def delete_scenario(
    campaign_id: str,
    requirement_id: str,
    scenario_id: str,
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
) -> dict[str, Any]:
    return await qa.delete_scenario(campaign_id, requirement_id, scenario_id)


@router.get("/campaigns/{campaign_id}/export")
async def export_features(
    campaign_id: str, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> Response:
    """Archive zip des fichiers `.feature` (un par exigence), cas de test inclus seulement."""
    campaign, data = await qa.export_zip(campaign_id)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", campaign.name).strip("-") or "campagne"
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="tests-{name}-{campaign.id}.zip"'},
    )


@router.post("/campaigns/{campaign_id}/push")
async def push_to_xray(
    campaign_id: str, body: PushIn, context: FromDishka[AuthContext], qa: FromDishka[QaUseCases]
) -> dict[str, Any]:
    """Envoie les cas de test dans Jira (Xray) et les range dans un plan de test."""
    record = await qa.push(
        context.user,
        campaign_id,
        project_key=body.project_key,
        plan_summary=body.plan_summary,
        requirement_ids=body.requirement_ids,
        reuse_plan=body.reuse_plan,
        create_execution=body.create_execution,
    )
    QA_PUSHES.inc()
    return record


@router.get("/campaigns/{campaign_id}/activity")
async def get_activity(
    campaign_id: str,
    request: Request,
    context: FromDishka[AuthContext],
    qa: FromDishka[QaUseCases],
    after: Annotated[str, Query(max_length=41)] = "0",
    follow: bool = True,
    last_event_id: Annotated[str | None, Header(max_length=41)] = None,
) -> StreamingResponse:
    """Fil d'activité en direct de l'agent sur la campagne (extraction, affinage, cas de test)."""
    cursor = last_event_id or after
    if not _CURSOR.match(cursor):
        raise InvalidInputError("Curseur d'activité invalide.")
    feed = await qa.activity_feed(campaign_id)
    return StreamingResponse(
        _activity_stream(request, feed, campaign_id, cursor, follow),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
