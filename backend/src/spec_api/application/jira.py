"""Cas d'usage : état de la connexion Jira du portail et liste des projets."""

from __future__ import annotations

from dataclasses import dataclass

from spec_api.domain.jira import JiraError, JiraProject

from .ports import JiraGateway


@dataclass(frozen=True)
class JiraStatus:
    configured: bool
    connected: bool
    base_url: str
    account: str
    default_project: str
    error: str = ""


class JiraUseCases:
    def __init__(self, jira: JiraGateway) -> None:
        self._jira = jira

    async def status(self, default_project: str) -> JiraStatus:
        """Vérifie les identifiants en demandant à Jira qui est connecté."""
        if not self._jira.enabled:
            return JiraStatus(False, False, self._jira.base_url, "", default_project)
        try:
            account = await self._jira.myself()
        except JiraError as exc:
            return JiraStatus(True, False, self._jira.base_url, "", default_project, exc.message)
        name = account.display_name or account.email
        return JiraStatus(True, True, self._jira.base_url, name, default_project)

    async def projects(self) -> list[JiraProject]:
        return await self._jira.projects()
