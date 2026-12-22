"""Runs de génération, régénérations de section et progression."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from .errors import InvalidInputError

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}$")
_LANGUAGE = re.compile(r"^[^\W\d_][\w '\-()]{1,39}$")
_RUN_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
_SECTION_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,120}$")
MAX_FEEDBACK_CHARS = 4000


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED)


class SourceKind(StrEnum):
    GITHUB = "github"
    ZIP = "zip"


class StepState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Étapes du workflow `generate-spec`, dans l'ordre d'exécution.
STEPS: tuple[tuple[str, str], ...] = (
    ("ingest", "Récupération du dépôt"),
    ("plan", "Plan et contexte"),
    ("index", "Carte du dépôt"),
    ("write_sections", "Rédaction des sections"),
    ("review", "Relecture automatique"),
    ("assemble", "Assemblage de la spec"),
)


@dataclass
class Step:
    name: str
    label: str
    state: StepState = StepState.PENDING
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "state": self.state.value,
            "error": self.error,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Step:
        def parse(value: str | None) -> datetime | None:
            return datetime.fromisoformat(value) if value else None

        return cls(
            name=data["name"],
            label=data["label"],
            state=StepState(data["state"]),
            error=data.get("error", ""),
            started_at=parse(data.get("started_at")),
            finished_at=parse(data.get("finished_at")),
        )


def initial_steps() -> list[Step]:
    return [Step(name, label) for name, label in STEPS]


@dataclass
class Run:
    id: str
    repo: str
    ref: str
    source_kind: SourceKind
    source_zip_key: str
    template_id: str | None
    template_name: str
    language: str
    status: RunStatus
    workflow_run_id: str
    error: str
    created_by: str | None
    created_at: datetime
    finished_at: datetime | None = None
    commit_sha: str = ""
    # Totaux du rapport final (citations, incertitudes, tokens), figés à la fin du run.
    summary: dict[str, Any] | None = None
    # État des étapes, figé à la fin du run : Hatchet ne garde pas l'historique indéfiniment.
    steps: list[Step] = field(default_factory=list)

    @property
    def prefix(self) -> str:
        return f"runs/{self.id}"


@dataclass
class Regeneration:
    id: str
    run_id: str
    section_id: str
    feedback: str
    status: RunStatus
    workflow_run_id: str
    error: str
    created_by: str | None
    created_at: datetime
    finished_at: datetime | None = None


def new_run_id(now: datetime) -> str:
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def check_run_id(run_id: str) -> str:
    if not _RUN_ID.match(run_id):
        raise InvalidInputError("Identifiant de run invalide.")
    return run_id


def check_section_id(section_id: str) -> str:
    if not _SECTION_ID.match(section_id):
        raise InvalidInputError("Identifiant de section invalide.")
    return section_id


def normalize_repo(repo: str) -> str:
    """Accepte `owner/name` ou une URL GitHub et renvoie `owner/name`."""
    value = repo.strip()
    value = re.sub(r"^(https?://)?(www\.)?github\.com/", "", value)
    value = re.sub(r"\.git$", "", value).strip("/")
    value = "/".join(value.split("/")[:2])
    if not _REPO.match(value) or ".." in value:
        raise InvalidInputError("Dépôt GitHub invalide : attendu « propriétaire/nom » ou une URL github.com.")
    return value


def check_ref(ref: str) -> str:
    value = ref.strip()
    if value and (not _REF.match(value) or ".." in value):
        raise InvalidInputError("Référence Git invalide (branche, tag ou commit).")
    return value


def check_language(language: str) -> str:
    value = language.strip()
    if value and not _LANGUAGE.match(value):
        raise InvalidInputError("Langue invalide.")
    return value


MAX_CHAT_COMMENTS = 10
MAX_QUOTE_CHARS = 2000
QUOTE_CONTEXT_CHARS = 80


@dataclass(frozen=True, slots=True)
class PassageComment:
    """Commentaire posé sur un passage surligné de la spec (ancrage par citation, comme le
    `TextQuoteSelector` du W3C : le texte exact et un peu de ce qui l'entoure)."""

    section_id: str
    quote: str
    comment: str
    prefix: str = ""
    suffix: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "section_id": self.section_id,
            "quote": self.quote,
            "comment": self.comment,
            "prefix": self.prefix,
            "suffix": self.suffix,
        }


def check_passage_comments(comments: list[PassageComment], section_ids: set[str]) -> list[PassageComment]:
    if len(comments) > MAX_CHAT_COMMENTS:
        raise InvalidInputError(f"Trop de commentaires à la fois (plus de {MAX_CHAT_COMMENTS}).")
    checked = []
    for item in comments:
        quote, comment = item.quote.strip(), item.comment.strip()
        if item.section_id not in section_ids:
            raise InvalidInputError("Un commentaire vise une section inconnue.")
        if not quote or not comment:
            raise InvalidInputError("Un commentaire doit porter un passage et un texte.")
        if len(quote) > MAX_QUOTE_CHARS:
            raise InvalidInputError(f"Passage surligné trop long (plus de {MAX_QUOTE_CHARS} caractères).")
        if len(comment) > MAX_FEEDBACK_CHARS:
            raise InvalidInputError(f"Commentaire trop long (plus de {MAX_FEEDBACK_CHARS} caractères).")
        checked.append(
            PassageComment(
                section_id=item.section_id,
                quote=quote,
                comment=comment,
                prefix=item.prefix[-QUOTE_CONTEXT_CHARS:],
                suffix=item.suffix[:QUOTE_CONTEXT_CHARS],
            )
        )
    return checked


def check_chat_message(message: str, *, optional: bool = False) -> str:
    value = message.strip()
    if not value and optional:
        return ""
    if not value:
        raise InvalidInputError("Le message est vide.")
    if len(value) > MAX_FEEDBACK_CHARS:
        raise InvalidInputError(f"Message trop long (plus de {MAX_FEEDBACK_CHARS} caractères).")
    return value


def check_feedback(feedback: str) -> str:
    value = feedback.strip()
    if not value:
        raise InvalidInputError("Le retour de relecture est vide.")
    if len(value) > MAX_FEEDBACK_CHARS:
        raise InvalidInputError(f"Retour trop long (plus de {MAX_FEEDBACK_CHARS} caractères).")
    return value


def check_source_path(path: str) -> str:
    value = path.strip()
    while value.startswith("./"):
        value = value[2:]
    parts = value.split("/")
    if (
        not value
        or len(value) > 500
        or any(p in ("", "..") for p in parts)
        or "\\" in value
        or "\x00" in value
    ):
        raise InvalidInputError("Chemin de fichier invalide.")
    return value
