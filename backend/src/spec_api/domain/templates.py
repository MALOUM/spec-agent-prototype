"""Templates de spécification et leur découpage en sections.

Le découpage reprend à l'identique celui du worker (`spec_agent.template`) : l'aperçu montré
dans l'interface doit correspondre aux sections que le worker rédigera. Un test compare les deux.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from .errors import InvalidInputError

MAX_TEMPLATE_CHARS = 100_000
MAX_SECTIONS = 40

_H2 = re.compile(r"^##\s+(.+?)\s*$")
_COMMENT = re.compile(r"<!--(.*?)-->", re.DOTALL)
_FENCE = re.compile(r"^(```|~~~)")


@dataclass(frozen=True)
class TemplateSection:
    id: str
    index: int
    title: str
    instructions: str
    static_text: str


@dataclass(frozen=True)
class ParsedTemplate:
    preamble: str
    sections: list[TemplateSection]


@dataclass
class Template:
    id: str
    name: str
    description: str
    content: str
    is_default: bool
    created_by: str | None
    created_at: datetime
    updated_at: datetime


def slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return slug or "section"


def parse_template(markdown: str) -> ParsedTemplate:
    """Chaque titre `## ` ouvre une section ; les commentaires HTML sont les consignes de l'agent."""
    preamble: list[str] = []
    blocks: list[tuple[str, list[str]]] = []
    in_fence = False
    for line in markdown.splitlines():
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        match = None if in_fence else _H2.match(line)
        if match:
            blocks.append((match.group(1), []))
        elif blocks:
            blocks[-1][1].append(line)
        else:
            preamble.append(line)

    sections: list[TemplateSection] = []
    seen: dict[str, int] = {}
    for index, (title, lines) in enumerate(blocks):
        body = "\n".join(lines)
        instructions = "\n".join(c.strip() for c in _COMMENT.findall(body)).strip()
        static_text = _COMMENT.sub("", body).strip()
        slug = slugify(title)
        seen[slug] = seen.get(slug, 0) + 1
        if seen[slug] > 1:
            slug = f"{slug}-{seen[slug]}"
        sections.append(TemplateSection(slug, index, title, instructions, static_text))

    return ParsedTemplate(preamble=_COMMENT.sub("", "\n".join(preamble)).strip(), sections=sections)


def validate_template(name: str, content: str) -> ParsedTemplate:
    if not 1 <= len(name.strip()) <= 120:
        raise InvalidInputError("Le nom du template doit faire entre 1 et 120 caractères.")
    if len(content) > MAX_TEMPLATE_CHARS:
        raise InvalidInputError(f"Template trop long (plus de {MAX_TEMPLATE_CHARS} caractères).")
    parsed = parse_template(content)
    if not parsed.sections:
        raise InvalidInputError("Le template ne contient aucune section (titre de niveau 2 « ## »).")
    if len(parsed.sections) > MAX_SECTIONS:
        raise InvalidInputError(f"Le template contient plus de {MAX_SECTIONS} sections.")
    return parsed
