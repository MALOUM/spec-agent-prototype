"""Découpage du template Markdown en sections."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass

_H2 = re.compile(r"^##\s+(.+?)\s*$")
_COMMENT = re.compile(r"<!--(.*?)-->", re.DOTALL)
_FENCE = re.compile(r"^(```|~~~)")


@dataclass
class Section:
    id: str
    index: int
    title: str
    instructions: str
    static_text: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParsedTemplate:
    preamble: str
    sections: list[Section]


def slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return slug or "section"


def parse_template(markdown: str) -> ParsedTemplate:
    """Chaque titre `## ` ouvre une section.

    Les commentaires HTML sous le titre sont les consignes pour l'agent ; le reste
    du texte de la section est conservé tel quel en tête de la section générée.
    Ce qui précède le premier `## ` (titre du document, intro) est le préambule.
    """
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

    sections: list[Section] = []
    seen: dict[str, int] = {}
    for index, (title, lines) in enumerate(blocks):
        body = "\n".join(lines)
        instructions = "\n".join(c.strip() for c in _COMMENT.findall(body)).strip()
        static_text = _COMMENT.sub("", body).strip()
        slug = slugify(title)
        seen[slug] = seen.get(slug, 0) + 1
        if seen[slug] > 1:
            slug = f"{slug}-{seen[slug]}"
        sections.append(Section(slug, index, title, instructions, static_text))

    clean_preamble = _COMMENT.sub("", "\n".join(preamble)).strip()
    return ParsedTemplate(preamble=clean_preamble, sections=sections)
