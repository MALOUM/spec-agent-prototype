"""Agent QA : campagnes (une spécification et ses documents de contexte), opérations de l'agent
(affinage des exigences, génération des cas de test) et envois vers Xray."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from .errors import InvalidInputError
from .runs import RunStatus

DOCUMENT_EXTENSIONS = (".md", ".markdown", ".txt", ".docx", ".pdf", ".pptx", ".html", ".htm")
MAX_CONTEXT_DOCUMENTS = 12
# « L'utilisateur sélectionne une ou deux exigences » : la limite laisse un peu de marge.
MAX_REQUIREMENTS_PER_GENERATION = 5
MAX_INSTRUCTIONS_CHARS = 2000
MAX_NAME_CHARS = 120

_REQUIREMENT_ID = re.compile(r"^EX-\d{3,4}$")
_SCENARIO_ID = re.compile(r"^EX-\d{3,4}-T\d{2,3}$")
_PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]{1,19}$")
_DOCUMENT_ID = re.compile(r"^[0-9a-f]{12}$")
_NAME = re.compile(r"^[^\x00-\x1f]{1,120}$")


class DocumentRole(StrEnum):
    SPEC = "spec"
    CONTEXT = "context"


class OperationKind(StrEnum):
    REFINE = "refine"
    GENERATE = "generate"


@dataclass
class QaDocument:
    id: str
    key: str
    filename: str
    role: DocumentRole
    size: int
    added_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "key": self.key,
            "filename": self.filename,
            "role": self.role.value,
            "size": self.size,
            "added_at": self.added_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QaDocument:
        return cls(
            id=data["id"],
            key=data["key"],
            filename=data["filename"],
            role=DocumentRole(data["role"]),
            size=int(data.get("size", 0)),
            added_at=datetime.fromisoformat(data["added_at"]),
        )

    def for_worker(self) -> dict[str, str]:
        return {"id": self.id, "key": self.key, "filename": self.filename, "role": self.role.value}


@dataclass
class Campaign:
    """Une spécification chargée, ses documents de contexte, ses exigences et ses cas de test."""

    id: str
    name: str
    language: str
    # État de l'extraction des exigences (étape 1).
    status: RunStatus
    workflow_run_id: str
    error: str
    created_by: str | None
    created_at: datetime
    finished_at: datetime | None = None
    documents: list[QaDocument] = field(default_factory=list)
    # Décomptes figés à la fin de l'extraction ou d'un affinage (exigences, types…).
    summary: dict[str, Any] | None = None
    # Envois vers Xray, du plus ancien au plus récent.
    pushes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def prefix(self) -> str:
        return f"qa/{self.id}"

    @property
    def spec(self) -> QaDocument | None:
        return next((d for d in self.documents if d.role is DocumentRole.SPEC), None)

    @property
    def context_documents(self) -> list[QaDocument]:
        return [d for d in self.documents if d.role is DocumentRole.CONTEXT]


@dataclass
class Operation:
    """Un travail de l'agent sur une campagne déjà extraite : affinage ou génération de cas de test."""

    id: str
    campaign_id: str
    kind: OperationKind
    requirement_ids: list[str]
    instructions: str
    status: RunStatus
    workflow_run_id: str
    error: str
    created_by: str | None
    created_at: datetime
    finished_at: datetime | None = None


def check_campaign_name(name: str) -> str:
    value = " ".join(name.split())
    if not value or not _NAME.match(value):
        raise InvalidInputError(f"Nom de campagne invalide (1 à {MAX_NAME_CHARS} caractères).")
    return value


def check_document_filename(filename: str) -> str:
    value = filename.strip()
    if not value.lower().endswith(DOCUMENT_EXTENSIONS):
        raise InvalidInputError(
            "Format non pris en charge. Formats lus : Markdown (.md), texte (.txt), Word (.docx), PDF, "
            "PowerPoint (.pptx), HTML."
        )
    return value[:200]


def check_requirement_ids(requirement_ids: list[str]) -> list[str]:
    unique = list(dict.fromkeys(requirement_ids))
    if not unique:
        raise InvalidInputError("Sélectionnez au moins une exigence.")
    if len(unique) > MAX_REQUIREMENTS_PER_GENERATION:
        raise InvalidInputError(
            f"Sélectionnez {MAX_REQUIREMENTS_PER_GENERATION} exigences au plus par génération : "
            "la couverture de chacune est alors poussée au maximum."
        )
    for requirement_id in unique:
        check_requirement_id(requirement_id)
    return unique


def check_requirement_id(requirement_id: str) -> str:
    if not _REQUIREMENT_ID.match(requirement_id):
        raise InvalidInputError("Identifiant d'exigence invalide.")
    return requirement_id


def check_scenario_id(scenario_id: str) -> str:
    if not _SCENARIO_ID.match(scenario_id):
        raise InvalidInputError("Identifiant de cas de test invalide.")
    return scenario_id


def check_document_id(document_id: str) -> str:
    if not _DOCUMENT_ID.match(document_id):
        raise InvalidInputError("Identifiant de document invalide.")
    return document_id


def check_instructions(instructions: str) -> str:
    value = instructions.strip()
    if len(value) > MAX_INSTRUCTIONS_CHARS:
        raise InvalidInputError(f"Consignes trop longues (plus de {MAX_INSTRUCTIONS_CHARS} caractères).")
    return value


def check_project_key(project_key: str) -> str:
    value = project_key.strip().upper()
    if not _PROJECT_KEY.match(value):
        raise InvalidInputError("Clé de projet Jira invalide (par exemple « QA » ou « PORTAIL »).")
    return value


def check_summary(summary: str) -> str:
    value = " ".join(summary.split())
    if not value or len(value) > 250:
        raise InvalidInputError("Titre du plan de test invalide (1 à 250 caractères).")
    return value


def feature_filename(requirement_id: str, title: str) -> str:
    # « expirées » devient « expirees » : les accents sont retirés, pas les lettres qui les portent.
    plain = unicodedata.normalize("NFKD", title.lower()).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:60]
    return f"{requirement_id}{'-' + slug if slug else ''}.feature"
