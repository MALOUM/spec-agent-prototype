"""Agent PO : backlog (epics et user stories) tiré d'un document, modifié puis envoyé dans Jira."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from .errors import ConflictError, InvalidInputError, NotFoundError

_BACKLOG_ID = re.compile(r"^[0-9a-f]{32}$")
_ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_LANGUAGE = re.compile(r"^[^\W\d_][\w '\-()]{1,39}$")

MIN_DOCUMENT_CHARS = 40
MAX_DOCUMENT_CHARS = 1_000_000
MAX_EPICS = 40
MAX_STORIES = 60
MAX_CRITERIA = 20
MAX_INSTRUCTION_CHARS = 2000
POINTS = (1, 2, 3, 5, 8, 13, 21)
PRIORITIES = ("high", "medium", "low")
PRIORITY_LABELS = {"high": "haute", "medium": "moyenne", "low": "basse"}
REFINE_SCOPES = ("story", "epic", "new_epic")
JIRA_LABEL = "agent-po"


class BacklogStatus(StrEnum):
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"


@dataclass
class Backlog:
    id: str
    title: str
    document_name: str
    document_chars: int
    language: str
    status: BacklogStatus
    workflow_run_id: str
    error: str
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    # Epics et stories, tels que l'écran les affiche (voir `clean_epics`).
    epics: list[dict[str, Any]] = field(default_factory=list)
    # Augmente à chaque modification : deux personnes ne s'écrasent pas sans le savoir.
    version: int = 1
    # Dernier affinage demandé : {"status": running|done|failed, "turn_id", "scope", …}.
    refine: dict[str, Any] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    jira_project_key: str = ""

    @property
    def prefix(self) -> str:
        return f"po/{self.id}"

    @property
    def refining(self) -> bool:
        return bool(self.refine and self.refine.get("status") == "running")

    @property
    def story_count(self) -> int:
        return sum(len(epic["stories"]) for epic in self.epics)

    @property
    def pushed_count(self) -> int:
        items = [*self.epics, *(story for epic in self.epics for story in epic["stories"])]
        return sum(1 for item in items if item.get("jira"))


def new_item_id() -> str:
    return secrets.token_hex(6)


def check_backlog_id(value: str) -> str:
    if not _BACKLOG_ID.match(value):
        raise NotFoundError("Backlog introuvable.")
    return value


def check_title(value: str) -> str:
    title = " ".join(value.split())
    if not 1 <= len(title) <= 160:
        raise InvalidInputError("Le titre du backlog doit faire entre 1 et 160 caractères.")
    return title


def check_language(value: str) -> str:
    language = value.strip()
    if language and not _LANGUAGE.match(language):
        raise InvalidInputError("Langue invalide.")
    return language


def check_document(content: str) -> str:
    if "\x00" in content:
        raise InvalidInputError("Le document doit être un fichier texte (Markdown ou texte brut).")
    if len(content.strip()) < MIN_DOCUMENT_CHARS:
        raise InvalidInputError("Le document est vide ou trop court pour en tirer un backlog.")
    if len(content) > MAX_DOCUMENT_CHARS:
        raise InvalidInputError("Document trop volumineux (plus d'un million de caractères).")
    return content


def check_instruction(value: str) -> str:
    instruction = value.strip()
    if not instruction:
        raise InvalidInputError("Décrivez ce que l'agent doit changer.")
    if len(instruction) > MAX_INSTRUCTION_CHARS:
        raise InvalidInputError(f"Demande trop longue (plus de {MAX_INSTRUCTION_CHARS} caractères).")
    return instruction


# -- mise au propre des epics et des stories -----------------------------------------------


def _line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if not isinstance(value, (dict, list)) else ""


def _block(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit] if not isinstance(value, (dict, list)) else ""


def _item_id(value: Any, taken: set[str]) -> str:
    """Identifiant gardé s'il est valide et pas déjà pris, sinon un nouveau."""
    candidate = str(value or "")
    if not _ITEM_ID.match(candidate) or candidate in taken:
        candidate = new_item_id()
    taken.add(candidate)
    return candidate


def _story(raw: dict[str, Any], taken: set[str]) -> dict[str, Any]:
    criteria = raw.get("acceptance_criteria")
    points = raw.get("points")
    priority = str(raw.get("priority") or "").lower()
    return {
        "id": _item_id(raw.get("id"), taken),
        "title": _line(raw.get("title"), 200) or "Story sans titre",
        "as_a": _line(raw.get("as_a"), 200),
        "i_want": _line(raw.get("i_want"), 600),
        "so_that": _line(raw.get("so_that"), 600),
        "acceptance_criteria": [
            text for text in (_line(c, 600) for c in (criteria if isinstance(criteria, list) else [])) if text
        ][:MAX_CRITERIA],
        "priority": priority if priority in PRIORITIES else "medium",
        "points": points if isinstance(points, int) and points in POINTS else None,
        "source": _line(raw.get("source"), 200),
        "jira": None,
    }


def clean_epics(raw: Any) -> list[dict[str, Any]]:
    """Epics et stories au format du backlog, sans rien de ce qui touche à Jira.

    Sert pour ce que rend le worker comme pour ce que l'écran renvoie : les identifiants sont
    uniques dans tout le backlog, les textes bornés, les valeurs hors liste ramenées au défaut.
    """
    if not isinstance(raw, list):
        raise InvalidInputError("Backlog invalide.")
    if len(raw) > MAX_EPICS:
        raise InvalidInputError(f"Trop d'epics (plus de {MAX_EPICS}).")
    taken: set[str] = set()
    epics: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise InvalidInputError("Epic invalide.")
        listed = item.get("stories")
        stories: list[Any] = listed if isinstance(listed, list) else []
        if len(stories) > MAX_STORIES:
            raise InvalidInputError(f"Trop de stories dans un epic (plus de {MAX_STORIES}).")
        epic_id = _item_id(item.get("id"), taken)
        epics.append(
            {
                "id": epic_id,
                "title": _line(item.get("title"), 200) or "Epic sans titre",
                "description": _block(item.get("description"), 4000),
                "scope": _line(item.get("scope"), 600),
                "stories": [_story(story, taken) for story in stories if isinstance(story, dict)],
                "jira": None,
            }
        )
    return epics


def _jira_links(epics: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    links: dict[str, dict[str, Any]] = {}
    for epic in epics:
        for item in (epic, *epic["stories"]):
            if item.get("jira"):
                links[item["id"]] = item["jira"]
    return links


def keep_jira_links(epics: list[dict[str, Any]], previous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reporte sur `epics` les tickets Jira déjà créés (retrouvés par identifiant).

    Le lien n'est jamais lu dans ce que l'écran ou le modèle renvoie : seul l'envoi l'écrit.
    """
    links = _jira_links(previous)
    for epic in epics:
        for item in (epic, *epic["stories"]):
            item["jira"] = links.get(item["id"])
    return epics


def find_epic(epics: list[dict[str, Any]], epic_id: str) -> dict[str, Any] | None:
    return next((epic for epic in epics if epic["id"] == epic_id), None)


def outline(epics: list[dict[str, Any]]) -> str:
    """Plan du backlog donné à l'agent pour qu'il situe ce qu'il affine."""
    lines: list[str] = []
    for number, epic in enumerate(epics, 1):
        lines.append(f"{number}. {epic['title']}")
        lines += [f"   - {story['title']}" for story in epic["stories"]]
    return "\n".join(lines)


def apply_refinement(
    epics: list[dict[str, Any]], result: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Backlog après un affinage, et identifiants de ce qui a changé.

    Les éléments déjà là passent en premier dans `clean_epics` : ils gardent leurs identifiants,
    et ce que rend l'agent ne peut pas en réutiliser un. Lève ConflictError si la cible a disparu.
    """
    scope = str(result.get("scope") or "")
    current = clean_epics(epics)
    keep_jira_links(current, epics)
    if scope == "new_epic":
        added = clean_epics([*current, result.get("epic") or {}])[-1]
        return [*current, added], [added["id"]]
    if scope == "epic":
        given = result.get("epic")
        raw: dict[str, Any] = given if isinstance(given, dict) else {}
        position = next((i for i, epic in enumerate(current) if epic["id"] == raw.get("id")), None)
        if position is None:
            raise ConflictError("L'epic affiné a été supprimé entre-temps.")
        others = current[:position] + current[position + 1 :]
        refined = clean_epics([*others, raw])[-1]
        merged = current[:position] + [refined] + current[position + 1 :]
        return keep_jira_links(merged, epics), [refined["id"], *(s["id"] for s in refined["stories"])]
    if scope == "story":
        epic = find_epic(current, str(result.get("epic_id") or ""))
        story_id = str(result.get("story_id") or "")
        position = (
            next((i for i, s in enumerate(epic["stories"]) if s["id"] == story_id), None) if epic else None
        )
        stories = result.get("stories") if isinstance(result.get("stories"), list) else []
        if epic is None or position is None or not stories:
            raise ConflictError("La story affinée a été supprimée entre-temps.")
        taken = {item["id"] for e in current for item in (e, *e["stories"])} - {story_id}
        replaced = [_story(story, taken) for story in stories if isinstance(story, dict)]
        epic["stories"][position : position + 1] = replaced
        return keep_jira_links(current, epics), [story["id"] for story in replaced]
    raise InvalidInputError("Portée d'affinage inconnue.")


# -- contenu envoyé dans Jira -------------------------------------------------------------


def story_sentence(story: dict[str, Any]) -> str:
    parts = []
    if story.get("as_a"):
        parts.append(f"**En tant que** {story['as_a']}")
    if story.get("i_want"):
        parts.append(f"**je veux** {story['i_want']}")
    if story.get("so_that"):
        parts.append(f"**afin de** {story['so_that']}")
    return ", ".join(parts) + "." if parts else ""


def story_description(story: dict[str, Any]) -> str:
    """Description Markdown du ticket d'une story : phrase, critères d'acceptation, estimation."""
    blocks = [story_sentence(story)]
    if story["acceptance_criteria"]:
        blocks.append(
            "## Critères d'acceptation\n\n" + "\n".join(f"- {c}" for c in story["acceptance_criteria"])
        )
    facts = [f"Priorité : {PRIORITY_LABELS[story['priority']]}"]
    if story.get("points"):
        facts.insert(0, f"Estimation : {story['points']} points")
    if story.get("source"):
        facts.append(f"Source : {story['source']}")
    blocks.append(" · ".join(facts))
    return "\n\n".join(block for block in blocks if block)


def epic_description(epic: dict[str, Any]) -> str:
    blocks = [epic["description"]]
    if epic.get("scope"):
        blocks.append(f"Périmètre : {epic['scope']}")
    return "\n\n".join(block for block in blocks if block)


def content_hash(summary: str, description: str, parent: str = "") -> str:
    """Empreinte de ce qui a été envoyé : un ticket inchangé n'est pas renvoyé."""
    return hashlib.sha256(f"{summary}\n{parent}\n{description}".encode()).hexdigest()[:16]
