from typing import Annotated

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Path, Query

from spec_api.application.auth import AuthContext
from spec_api.application.prompts import PromptUseCases
from spec_api.domain.apps import SPECIFICATIONS
from spec_api.presentation.access import app_access
from spec_api.presentation.schemas import PromptOut, PromptPublishIn, PromptSummaryOut

router = APIRouter(
    prefix="/prompts",
    tags=["prompts"],
    route_class=DishkaRoute,
    dependencies=[Depends(app_access(SPECIFICATIONS))],
)


@router.get("")
async def list_prompts(
    context: FromDishka[AuthContext], prompts: FromDishka[PromptUseCases]
) -> list[PromptSummaryOut]:
    return [PromptSummaryOut.of(prompt, prompts.url(prompt.name)) for prompt in await prompts.all()]


@router.get("/{name}")
async def get_prompt(
    name: str,
    context: FromDishka[AuthContext],
    prompts: FromDishka[PromptUseCases],
    version: Annotated[int | None, Query(ge=1)] = None,
) -> PromptOut:
    return PromptOut.of(await prompts.get(name, version), prompts.url(name))


@router.post("/{name}/versions/{version}/restore", status_code=201)
async def restore_prompt(
    name: str,
    version: Annotated[int, Path(ge=1)],
    context: FromDishka[AuthContext],
    prompts: FromDishka[PromptUseCases],
) -> PromptOut:
    restored = await prompts.restore(context.user, name, version)
    return PromptOut.of(restored, prompts.url(name))


@router.post("/{name}/versions", status_code=201)
async def publish_prompt(
    name: str, body: PromptPublishIn, context: FromDishka[AuthContext], prompts: FromDishka[PromptUseCases]
) -> PromptOut:
    published = await prompts.publish(context.user, name, body.text, body.commit_message)
    return PromptOut.of(published, prompts.url(name))
