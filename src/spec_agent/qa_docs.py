"""Agent QA : lecture des documents chargés (spécification, documents de contexte).

Un document devient du texte Markdown, découpé deux fois :

- en **sections** (les grands titres), unité de travail de l'extraction des exigences ;
- en **passages** d'une page d'écran environ, unité de la recherche (`qa_rag`). Chaque passage
  garde le chemin de ses titres : c'est ce qui lui donne son contexte une fois sorti du document.

Formats lus : Markdown et texte brut, Word (.docx), PDF (texte seulement, sans mise en page).
"""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import asdict, dataclass

from .template import slugify

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^(```|~~~)")

SUPPORTED_EXTENSIONS = (".md", ".markdown", ".txt", ".docx", ".pdf")
# Une section sans titre exploitable (PDF, texte brut) est découpée à cette taille.
FALLBACK_SECTION_CHARS = 6000
CHUNK_CHARS = 1200
CHUNK_MIN_CHARS = 200


class DocumentError(ValueError):
    """Document illisible : le message est écrit pour l'utilisateur."""


@dataclass
class DocSection:
    id: str
    index: int
    title: str
    text: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Chunk:
    id: str
    doc_id: str
    filename: str
    role: str
    section_id: str
    section_title: str
    path: str
    text: str

    @property
    def searchable(self) -> str:
        """Texte indexé : le passage précédé de son document et de ses titres."""
        return f"{self.filename} > {self.path}\n{self.text}" if self.path else f"{self.filename}\n{self.text}"

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.searchable.encode("utf-8")).hexdigest()  # noqa: S324 - clé de cache

    def to_dict(self) -> dict:
        return {**asdict(self), "digest": self.digest}


# -- conversion en texte --------------------------------------------------------


def _docx_to_markdown(data: bytes) -> str:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover - dépendance du worker
        raise DocumentError("La lecture des fichiers Word n'est pas installée sur ce worker.") from exc
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise DocumentError("Fichier Word illisible : enregistrez-le au format .docx et rechargez-le.") from exc
    lines: list[str] = []
    for block in document.element.body.iterchildren():
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = docx.text.paragraph.Paragraph(block, document)
            text = paragraph.text.strip()
            if not text:
                lines.append("")
                continue
            style = (paragraph.style.name or "").lower() if paragraph.style is not None else ""
            level = re.search(r"(?:heading|titre)\s*(\d)", style)
            if level:
                lines += ["", "#" * min(int(level.group(1)), 6) + " " + text, ""]
            elif style.startswith("title"):
                lines += ["# " + text, ""]
            elif "list" in style or "liste" in style:
                lines.append("- " + text)
            else:
                lines += [text, ""]
        elif tag == "tbl":
            table = docx.table.Table(block, document)
            rows = [[" ".join(cell.text.split()) for cell in row.cells] for row in table.rows]
            if rows:
                lines += ["", "| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])]
                lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
                lines.append("")
    return "\n".join(lines)


def _pdf_to_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dépendance du worker
        raise DocumentError("La lecture des fichiers PDF n'est pas installée sur ce worker.") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:
        raise DocumentError("PDF illisible ou protégé : exportez-le sans mot de passe et rechargez-le.") from exc
    if not any(pages):
        raise DocumentError("Ce PDF ne contient pas de texte (pages scannées ?). Chargez une version texte.")
    return "\n\n".join(f"## Page {number}\n\n{text}" for number, text in enumerate(pages, 1) if text)


def to_markdown(filename: str, data: bytes) -> str:
    """Texte Markdown d'un document chargé. Lève `DocumentError` s'il est illisible ou vide."""
    name = filename.lower()
    if name.endswith(".docx"):
        text = _docx_to_markdown(data)
    elif name.endswith(".pdf"):
        text = _pdf_to_text(data)
    elif name.endswith((".md", ".markdown", ".txt")):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
    else:
        raise DocumentError(f"Format non pris en charge : {filename}. Formats lus : Markdown, texte, Word (.docx), PDF.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()
    if len(text) < 40:
        raise DocumentError(f"Le document « {filename} » est vide ou presque : rien à analyser.")
    return text


# -- sections -------------------------------------------------------------------


def _headings(markdown: str) -> list[tuple[int, int, str]]:
    """(numéro de ligne, niveau, titre) des titres, hors blocs de code."""
    found = []
    in_fence = False
    for number, line in enumerate(markdown.splitlines()):
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING.match(line)
        if match:
            found.append((number, len(match.group(1)), match.group(2).strip()))
    return found


def section_level(markdown: str) -> int:
    """Niveau de titre qui découpe le document : le plus haut qui revient au moins deux fois."""
    counts: dict[int, int] = {}
    for _, level, _ in _headings(markdown):
        counts[level] = counts.get(level, 0) + 1
    for level in sorted(counts):
        if counts[level] >= 2:
            return level
    return 0


def _split_by_size(text: str, limit: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > limit:  # paragraphe géant (texte sans retour à la ligne)
            cut = paragraph.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if current:
                parts.append("\n\n".join(current))
                current, size = [], 0
            parts.append(paragraph[:cut])
            paragraph = paragraph[cut:].strip()
        if current and size + len(paragraph) > limit:
            parts.append("\n\n".join(current))
            current, size = [], 0
        current.append(paragraph)
        size += len(paragraph) + 2
    if current:
        parts.append("\n\n".join(current))
    return parts


def split_sections(markdown: str) -> list[DocSection]:
    """Découpe le document à ses grands titres. Sans titres, par blocs de taille fixe."""
    level = section_level(markdown)
    lines = markdown.splitlines()
    blocks: list[tuple[str, str]] = []
    if level:
        starts = [(number, title) for number, lvl, title in _headings(markdown) if lvl == level]
        preamble = "\n".join(lines[: starts[0][0]]).strip()
        # Le titre du document (niveau supérieur) seul ne fait pas une section.
        if len(re.sub(r"^#.*$", "", preamble, flags=re.MULTILINE).strip()) >= 80:
            blocks.append(("Préambule", preamble))
        for position, (number, title) in enumerate(starts):
            end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
            blocks.append((title, "\n".join(lines[number + 1 : end]).strip()))
    else:
        parts = _split_by_size(markdown, FALLBACK_SECTION_CHARS)
        blocks = [(f"Partie {n}" if len(parts) > 1 else "Document", part) for n, part in enumerate(parts, 1)]

    sections: list[DocSection] = []
    seen: dict[str, int] = {}
    for title, text in blocks:
        if not text.strip():
            continue
        slug = slugify(title)[:80]
        seen[slug] = seen.get(slug, 0) + 1
        if seen[slug] > 1:
            slug = f"{slug}-{seen[slug]}"
        sections.append(DocSection(slug, len(sections), title[:200], text))
    return sections


# -- passages -------------------------------------------------------------------


def chunk_section(doc_id: str, filename: str, role: str, section: DocSection, start: int = 0) -> list[Chunk]:
    """Passages d'une section : coupés aux sous-titres puis à la taille, chacun avec son chemin de titres."""
    pieces: list[tuple[str, str]] = []
    trail: list[tuple[int, str]] = []
    buffer: list[str] = []
    in_fence = False

    def path() -> str:
        return " > ".join([section.title, *(title for _, title in trail)])

    def flush() -> None:
        text = "\n".join(buffer).strip()
        buffer.clear()
        if text:
            for part in _split_by_size(text, CHUNK_CHARS):
                pieces.append((path(), part))

    for line in section.text.splitlines():
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            while trail and trail[-1][0] >= level:
                trail.pop()
            trail.append((level, match.group(2).strip()))
        else:
            buffer.append(line)
    flush()

    # Un passage trop court (une phrase sous un titre) rejoint le précédent du même chemin de tête.
    merged: list[tuple[str, str]] = []
    for item_path, text in pieces:
        if merged and len(text) < CHUNK_MIN_CHARS and len(merged[-1][1]) + len(text) <= CHUNK_CHARS * 1.5:
            previous_path, previous_text = merged[-1]
            label = item_path.removeprefix(previous_path).lstrip(" >")
            merged[-1] = (previous_path, f"{previous_text}\n\n{label + ' : ' if label else ''}{text}")
        else:
            merged.append((item_path, text))
    return [
        Chunk(
            id=f"{doc_id}:{start + offset}",
            doc_id=doc_id,
            filename=filename,
            role=role,
            section_id=section.id,
            section_title=section.title,
            path=item_path,
            text=text,
        )
        for offset, (item_path, text) in enumerate(merged)
    ]


def chunk_document(doc_id: str, filename: str, role: str, sections: list[DocSection]) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in sections:
        chunks += chunk_section(doc_id, filename, role, section, start=len(chunks))
    return chunks
