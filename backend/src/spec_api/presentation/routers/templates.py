from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends

from spec_api.application.auth import AuthContext
from spec_api.application.templates import TemplateUseCases
from spec_api.domain.apps import SPECIFICATIONS
from spec_api.presentation.access import app_access
from spec_api.presentation.schemas import TemplateIn, TemplateOut, TemplatePreviewIn, TemplatePreviewOut

router = APIRouter(
    prefix="/templates",
    tags=["templates"],
    route_class=DishkaRoute,
    dependencies=[Depends(app_access(SPECIFICATIONS))],
)


@router.get("")
async def list_templates(
    context: FromDishka[AuthContext], templates: FromDishka[TemplateUseCases]
) -> list[TemplateOut]:
    return [TemplateOut.of(template) for template in await templates.all()]


@router.post("/preview")
async def preview_template(
    body: TemplatePreviewIn, context: FromDishka[AuthContext], templates: FromDishka[TemplateUseCases]
) -> TemplatePreviewOut:
    return TemplatePreviewOut.of(templates.preview(body.content))


@router.post("", status_code=201)
async def create_template(
    body: TemplateIn, context: FromDishka[AuthContext], templates: FromDishka[TemplateUseCases]
) -> TemplateOut:
    template = await templates.create(
        context.user, name=body.name, description=body.description, content=body.content
    )
    return TemplateOut.of(template)


@router.get("/{template_id}")
async def get_template(
    template_id: str, context: FromDishka[AuthContext], templates: FromDishka[TemplateUseCases]
) -> TemplateOut:
    return TemplateOut.of(await templates.get(template_id))


@router.put("/{template_id}")
async def update_template(
    template_id: str,
    body: TemplateIn,
    context: FromDishka[AuthContext],
    templates: FromDishka[TemplateUseCases],
) -> TemplateOut:
    template = await templates.update(
        context.user, template_id, name=body.name, description=body.description, content=body.content
    )
    return TemplateOut.of(template)


@router.delete("/{template_id}", status_code=204)
async def delete_template(
    template_id: str, context: FromDishka[AuthContext], templates: FromDishka[TemplateUseCases]
) -> None:
    await templates.delete(context.user, template_id)
