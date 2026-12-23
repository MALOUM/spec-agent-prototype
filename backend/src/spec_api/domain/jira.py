"""Jira : ce que les applications du portail en manipulent (projets, types de ticket, tickets).

Commun aux applications qui envoient leur travail dans Jira (Agent PO, Agent QA).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import InvalidInputError, UpstreamError

_PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,19}$")
_ISSUE_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,19}-[1-9][0-9]{0,9}$")

# Niveaux de la hiérarchie Jira : 1 = epic, 0 = ticket standard (story, tâche…), -1 = sous-tâche.
EPIC_LEVEL = 1
STANDARD_LEVEL = 0


class JiraError(UpstreamError):
    """Jira a refusé une requête ou n'a pas répondu. Le message est écrit pour l'utilisateur."""

    code = "jira_error"


class JiraNotConfiguredError(JiraError):
    code = "jira_not_configured"


class JiraIssueGoneError(JiraError):
    """Le ticket visé n'existe plus dans Jira (supprimé ou déplacé)."""

    code = "jira_issue_gone"


@dataclass(frozen=True)
class JiraAccount:
    display_name: str
    email: str


@dataclass(frozen=True)
class JiraProject:
    key: str
    name: str


@dataclass(frozen=True)
class JiraIssueType:
    id: str
    name: str
    level: int
    subtask: bool = False


@dataclass(frozen=True)
class IssueDraft:
    """Contenu d'un ticket à créer ou à mettre à jour. `description` est en Markdown."""

    project_key: str
    issue_type_id: str
    summary: str
    description: str = ""
    parent_key: str = ""
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class IssueRef:
    key: str
    url: str


def check_project_key(value: str) -> str:
    key = value.strip().upper()
    if not _PROJECT_KEY.match(key):
        raise InvalidInputError("Clé de projet Jira invalide (exemple : PROJ).")
    return key


def is_issue_key(value: str) -> bool:
    return bool(_ISSUE_KEY.match(value))


def _named(types: list[JiraIssueType], names: tuple[str, ...]) -> JiraIssueType | None:
    by_name = {issue_type.name.strip().lower(): issue_type for issue_type in types}
    return next((by_name[name] for name in names if name in by_name), None)


def pick_epic_type(types: list[JiraIssueType]) -> JiraIssueType | None:
    """Type « Epic » du projet : celui du niveau 1, quel que soit son nom dans la langue du site."""
    level = [t for t in types if t.level == EPIC_LEVEL]
    return _named(level, ("epic", "épopée", "epopee")) or (level[0] if level else None)


def pick_story_type(types: list[JiraIssueType]) -> JiraIssueType | None:
    """Type des user stories : « Story » s'il existe, sinon le premier type standard du projet."""
    standard = [t for t in types if t.level == STANDARD_LEVEL and not t.subtask]
    return _named(standard, ("story", "user story", "récit", "recit", "histoire", "task", "tâche")) or (
        standard[0] if standard else None
    )
