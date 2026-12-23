from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from spec_api.application.auth import AuthContext
from spec_api.application.jira import JiraUseCases
from spec_api.infrastructure.settings import Settings
from spec_api.presentation.schemas import JiraProjectOut, JiraStatusOut

# Commun aux applications qui envoient dans Jira : ouvert à tout compte connecté. Rien ici ne
# renvoie le jeton ; les écritures dans Jira passent par les routes de chaque application.
router = APIRouter(prefix="/jira", tags=["jira"], route_class=DishkaRoute)


@router.get("/status")
async def jira_status(
    context: FromDishka[AuthContext], jira: FromDishka[JiraUseCases], settings: FromDishka[Settings]
) -> JiraStatusOut:
    return JiraStatusOut.of(await jira.status(settings.jira_project_key.strip().upper()))


@router.get("/projects")
async def jira_projects(
    context: FromDishka[AuthContext], jira: FromDishka[JiraUseCases]
) -> list[JiraProjectOut]:
    return [JiraProjectOut(key=project.key, name=project.name) for project in await jira.projects()]
