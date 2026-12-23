from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from spec_api.application.auth import AuthContext
from spec_api.application.prompts import PromptUseCases
from spec_api.application.system import SystemUseCases
from spec_api.domain.errors import PermissionDeniedError
from spec_api.infrastructure.settings import Settings
from spec_api.presentation.schemas import ServiceHealthOut, SystemStatusOut

router = APIRouter(prefix="/system", tags=["system"], route_class=DishkaRoute)


@router.get("/status")
async def status(
    context: FromDishka[AuthContext],
    system: FromDishka[SystemUseCases],
    prompts: FromDishka[PromptUseCases],
    settings: FromDishka[Settings],
) -> SystemStatusOut:
    # L'état de la plateforme sert aux applications : un compte qui n'en ouvre aucune n'a pas à le lire.
    if not context.user.accessible_apps:
        raise PermissionDeniedError("Vous n'avez accès à aucune application.")
    return SystemStatusOut(
        services=[ServiceHealthOut.of(health) for health in await system.health()],
        models=await system.models(),
        prompts_enabled=prompts.enabled,
        max_upload_mb=settings.max_upload_mb,
    )
