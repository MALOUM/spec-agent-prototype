"""Prompts de l'agent, gérés dans Langfuse."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .errors import InvalidInputError

MAX_PROMPT_CHARS = 60_000
_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,80}$")
# Tous les prompts de l'application portent cette étiquette dans Langfuse.
APP_TAG = "spec-agent"


@dataclass(frozen=True)
class PromptSummary:
    name: str
    description: str
    variables: list[str]
    latest_version: int
    labels: list[str]
    updated_at: datetime | None


@dataclass(frozen=True)
class PromptVersion:
    name: str
    version: int
    text: str
    labels: list[str]
    description: str
    variables: list[str]
    commit_message: str = ""
    versions: list[int] = field(default_factory=list)


def check_prompt_name(name: str) -> str:
    if not _NAME.match(name):
        raise InvalidInputError("Nom de prompt invalide.")
    return name


def variables_in(text: str) -> list[str]:
    return sorted(set(_VARIABLE.findall(text)))


def validate_prompt_text(text: str, allowed_variables: list[str]) -> None:
    if not text.strip():
        raise InvalidInputError("Le prompt est vide.")
    if len(text) > MAX_PROMPT_CHARS:
        raise InvalidInputError(f"Prompt trop long (plus de {MAX_PROMPT_CHARS} caractères).")
    unknown = [v for v in variables_in(text) if v not in allowed_variables]
    if unknown:
        allowed = ", ".join(allowed_variables) or "aucune"
        raise InvalidInputError(
            f"Variables inconnues : {', '.join(unknown)}. Variables disponibles pour ce prompt : {allowed}."
        )
