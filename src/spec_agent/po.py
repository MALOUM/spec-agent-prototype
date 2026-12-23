"""Agent PO : tire d'un document de spécification des epics et des user stories.

Deux temps, pour qu'un long document ne fasse pas déborder la réponse du modèle : un appel
découpe le document en epics, puis un appel par epic rédige ses stories (en parallèle).
L'affinage reprend un epic ou une story avec la demande de l'utilisateur.

Tout passe par S3, sous `po/<backlog>/` : l'API y dépose le document et les demandes d'affinage,
le worker y écrit le backlog, l'avancement et la cause d'un échec.
"""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from . import failures, prompts, runctx
from .config import Settings
from .index import _complete, add_usage, parse_json
from .storage import Storage
from .tracing import observe

STEP = "po"
MAX_EPICS = 12
MAX_STORIES = 12
MAX_CRITERIA = 10
# Environ 100 000 jetons : au-delà, la fin du document est laissée de côté et c'est signalé.
MAX_DOCUMENT_CHARS = 400_000
STORY_WORKERS = 4
POINTS = (1, 2, 3, 5, 8, 13)
PRIORITIES = ("high", "medium", "low")
SCOPES = ("story", "epic", "new_epic")


class BacklogError(ValueError):
    """Le modèle n'a pas rendu un backlog exploitable."""


def prefix(backlog_id: str) -> str:
    return f"po/{backlog_id}"


def document_key(backlog_id: str) -> str:
    return f"{prefix(backlog_id)}/document.md"


def backlog_key(backlog_id: str) -> str:
    return f"{prefix(backlog_id)}/backlog.json"


def progress_key(backlog_id: str) -> str:
    return f"{prefix(backlog_id)}/progress.json"


def error_key(backlog_id: str, turn_id: str = "") -> str:
    return f"{prefix(backlog_id)}/refine/{turn_id}.error.json" if turn_id else f"{prefix(backlog_id)}/error.json"


def refine_request_key(backlog_id: str, turn_id: str) -> str:
    return f"{prefix(backlog_id)}/refine/{turn_id}.request.json"


def refine_result_key(backlog_id: str, turn_id: str) -> str:
    return f"{prefix(backlog_id)}/refine/{turn_id}.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


# -- mise au propre de ce que rend le modèle ------------------------------------------


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if not isinstance(value, (dict, list)) else ""


def _block(value: Any, limit: int) -> str:
    """Texte sur plusieurs lignes (description d'un epic)."""
    return str(value or "").strip()[:limit] if not isinstance(value, (dict, list)) else ""


def clean_story(raw: Any, known_ids: set[str] | None = None) -> dict | None:
    """Story au format du backlog. `None` si elle n'a ni titre ni contenu."""
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), 200)
    i_want = _text(raw.get("i_want"), 600)
    if not title and not i_want:
        return None
    criteria = raw.get("acceptance_criteria")
    criteria = [criteria] if isinstance(criteria, str) else (criteria if isinstance(criteria, list) else [])
    points = raw.get("points")
    try:
        points = int(points) if points is not None and str(points).strip() != "" else None
    except (TypeError, ValueError):
        points = None
    if points is not None:
        # Ramené à la valeur la plus proche de la suite utilisée pour l'estimation.
        points = min(POINTS, key=lambda value: abs(value - points))
    priority = str(raw.get("priority") or "").strip().lower()
    story_id = str(raw.get("id") or "").strip()
    return {
        "id": story_id if known_ids is not None and story_id in known_ids else new_id(),
        "title": title or i_want[:200],
        "as_a": _text(raw.get("as_a"), 200),
        "i_want": i_want,
        "so_that": _text(raw.get("so_that"), 600),
        "acceptance_criteria": [text for text in (_text(c, 600) for c in criteria[:MAX_CRITERIA]) if text],
        "priority": priority if priority in PRIORITIES else "medium",
        "points": points,
        "source": _text(raw.get("source"), 200),
    }


def clean_stories(raw: Any, known_ids: set[str] | None = None, limit: int = MAX_STORIES) -> list[dict]:
    stories: list[dict] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        story = clean_story(item, known_ids)
        if story is None:
            continue
        if story["id"] in seen:  # le modèle a recopié deux fois le même identifiant
            story["id"] = new_id()
        seen.add(story["id"])
        stories.append(story)
    return stories[:limit]


def clean_epic(raw: Any, epic_id: str = "", known_story_ids: set[str] | None = None) -> dict | None:
    if not isinstance(raw, dict) or not _text(raw.get("title"), 200):
        return None
    return {
        "id": epic_id or new_id(),
        "title": _text(raw.get("title"), 200),
        "description": _block(raw.get("description"), 4000),
        "scope": _text(raw.get("scope"), 600),
        "stories": clean_stories(raw.get("stories"), known_story_ids, limit=MAX_STORIES * 2),
    }


def _json_call(settings: Settings, system: str, user: str, max_tokens: int, generation: str) -> tuple[dict, dict]:
    """Appel au modèle dont la réponse doit être un objet JSON. Une réponse illisible est redemandée une fois."""
    usage: dict = {}
    for attempt in (1, 2):
        text, counts = _complete(settings, settings.llm_model, system, user, max_tokens, generation)
        add_usage(usage, counts)
        try:
            return parse_json(text), usage
        except (ValueError, json.JSONDecodeError):
            if attempt == 2:
                raise BacklogError(
                    "Le modèle n'a pas rendu un résultat lisible (réponse coupée ou hors format). Relancez."
                ) from None
    raise BacklogError("Le modèle n'a pas répondu.")  # pragma: no cover


def _document(storage: Storage, backlog_id: str) -> tuple[str, bool]:
    text = storage.get_text(document_key(backlog_id))
    if not text.strip():
        raise BacklogError("Le document chargé est vide.")
    return text[:MAX_DOCUMENT_CHARS], len(text) > MAX_DOCUMENT_CHARS


def _outline(epics: list[dict]) -> str:
    return "\n".join(f"{n}. {epic['title']} : {epic.get('scope') or epic.get('description', '')[:200]}" for n, epic in enumerate(epics, 1))


# -- génération ------------------------------------------------------------------------


@observe(name="découpage en epics", as_type="chain", capture_input=False, capture_output=False)
def plan_epics(settings: Settings, document: str, language: str) -> tuple[list[dict], dict]:
    system = prompts.render(prompts.PO_EPICS, language=language, max_epics=str(MAX_EPICS))
    data, usage = _json_call(settings, system, f"<document>\n{document}\n</document>", 4000, "epics")
    epics = [epic for epic in (clean_epic(item) for item in (data.get("epics") or [])[:MAX_EPICS]) if epic]
    if not epics:
        raise BacklogError("Le modèle n'a tiré aucun epic de ce document. Est-ce bien une spécification ?")
    return epics, usage


@observe(name="stories d'un epic", as_type="chain", capture_input=False, capture_output=False)
def write_stories(settings: Settings, document: str, epics: list[dict], epic: dict, language: str) -> tuple[list[dict], dict]:
    system = prompts.render(
        prompts.PO_STORIES,
        language=language,
        max_stories=str(MAX_STORIES),
        story_format=prompts.PO_STORY_FORMAT,
    )
    user = (
        f"<document>\n{document}\n</document>\n\n<epics>\n{_outline(epics)}\n</epics>\n\n"
        f"Epic à détailler : « {epic['title']} »\n{epic['description']}\nPérimètre : {epic.get('scope', '')}"
    )
    data, usage = _json_call(settings, system, user, min(settings.llm_max_tokens, 8000), f"stories · {epic['title'][:40]}")
    return clean_stories(data.get("stories")), usage


def generate(settings: Settings, storage: Storage, backlog_id: str, language: str = "") -> dict:
    """Écrit `po/<id>/backlog.json` à partir du document déposé par l'API."""
    language = language or settings.language
    document, truncated = _document(storage, backlog_id)
    usage: dict = {}

    def progress(phase: str, done: int, total: int) -> None:
        storage.put_json(progress_key(backlog_id), {"phase": phase, "done": done, "total": total, "at": _now()})

    with runctx.bind(backlog_id, STEP, "", "", prompts.store(settings).resolve_all()):
        progress("epics", 0, 0)
        epics, counts = plan_epics(settings, document, language)
        add_usage(usage, counts)
        progress("stories", 0, len(epics))

        def detail(epic: dict) -> tuple[list[dict], dict]:
            return write_stories(settings, document, epics, epic, language)

        done = 0
        with ThreadPoolExecutor(max_workers=STORY_WORKERS) as pool:
            for epic, (stories, counts) in zip(epics, pool.map(runctx.carry(detail), epics)):
                epic["stories"] = stories
                add_usage(usage, counts)
                done += 1
                progress("stories", done, len(epics))

    result = {
        "backlog_id": backlog_id,
        "language": language,
        "model": settings.llm_model_label,
        "generated_at": _now(),
        "document_truncated": truncated,
        "epics": epics,
        "usage": usage,
    }
    storage.put_json(backlog_key(backlog_id), result)
    return result


# -- affinage --------------------------------------------------------------------------


def _story_ids(epic: dict | None) -> set[str]:
    return {str(s.get("id")) for s in (epic or {}).get("stories") or [] if isinstance(s, dict)}


@observe(name="affinage du backlog", as_type="chain", capture_input=False, capture_output=False)
def refine(settings: Settings, storage: Storage, backlog_id: str, turn_id: str) -> dict:
    """Applique une demande d'affinage. Rejouer un tour déjà traité ne refait rien."""
    result_key = refine_result_key(backlog_id, turn_id)
    if storage.exists(result_key):
        return storage.get_json(result_key)
    request = storage.get_json(refine_request_key(backlog_id, turn_id))
    scope = str(request.get("scope") or "")
    if scope not in SCOPES:
        raise BacklogError(f"Portée d'affinage inconnue : {scope}")
    language = str(request.get("language") or settings.language)
    epic = request.get("epic") if isinstance(request.get("epic"), dict) else None
    story_id = str(request.get("story_id") or "")
    document, _ = _document(storage, backlog_id)

    if scope == "story":
        target = next((s for s in (epic or {}).get("stories") or [] if s.get("id") == story_id), None)
        if target is None:
            raise BacklogError("La story à affiner est introuvable dans la demande.")
        element = {"epic": {"title": (epic or {}).get("title", "")}, "story": target}
    elif scope == "epic":
        if epic is None:
            raise BacklogError("L'epic à affiner est absent de la demande.")
        element = {"epic": epic}
    else:
        element = {}

    with runctx.bind(backlog_id, STEP, "", "", prompts.store(settings).resolve_all()):
        system = prompts.render(prompts.PO_REFINE, language=language, story_format=prompts.PO_STORY_FORMAT)
        user = (
            f"<document>\n{document}\n</document>\n\n<plan_du_backlog>\n{request.get('outline', '')}\n</plan_du_backlog>\n\n"
            f"<portee>{scope}</portee>\n<element>\n{json.dumps(element, ensure_ascii=False, indent=1)}\n</element>\n\n"
            f"<demande>\n{request.get('instruction', '')}\n</demande>"
        )
        data, usage = _json_call(settings, system, user, min(settings.llm_max_tokens, 8000), f"affinage · {scope}")

    result: dict = {"turn_id": turn_id, "scope": scope, "at": _now(), "usage": usage, "model": settings.llm_model_label}
    if scope == "story":
        raw = data.get("stories") if isinstance(data.get("stories"), list) else [data.get("story") or data]
        stories = clean_stories(raw, {story_id})
        if not stories:
            raise BacklogError("Le modèle n'a rendu aucune story.")
        result.update({"epic_id": (epic or {}).get("id", ""), "story_id": story_id, "stories": stories})
    else:
        raw_epic = data.get("epic") if isinstance(data.get("epic"), dict) else data
        cleaned = clean_epic(raw_epic, (epic or {}).get("id", "") if scope == "epic" else "", _story_ids(epic))
        if cleaned is None:
            raise BacklogError("Le modèle n'a pas rendu l'epic.")
        result["epic"] = cleaned
    storage.put_json(result_key, result)
    return result


def record_failure(storage: Storage, backlog_id: str, exc: BaseException, turn_id: str = "") -> None:
    """Cause lisible de l'échec, pour l'écran. Ne lève jamais."""
    try:
        told = failures.explain(exc)
        if isinstance(exc, BacklogError):
            told = {"message": str(exc), "hint": "", "detail": "", "type": "BacklogError"}
        storage.put_json(error_key(backlog_id, turn_id), {**told, "at": _now()})
    except Exception:  # noqa: BLE001 - l'erreur d'origine doit rester celle de la tâche
        pass
