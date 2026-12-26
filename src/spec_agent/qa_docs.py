"""Agent QA : lecture des documents chargés (spécification, documents de contexte).

Un document devient du texte Markdown, découpé deux fois :

- en **sections** (les grands titres), unité de travail de l'extraction des exigences ;
- en **passages** d'une page d'écran environ, unité de la recherche (`qa_rag`). Chaque passage
  garde le chemin de ses titres, et reçoit à l'ingestion une phrase qui le situe dans le
  document (`qa_rag.contextualize`) : c'est ce qui lui donne son contexte une fois sorti du document.

Formats lus : Markdown et texte brut, Word (.docx), PDF, PowerPoint (.pptx), HTML.

Lecture
- **PDF** : transcrit en Markdown par un modèle, par lots de pages (`qa_pdf`, réglage
  `QA_PDF_READER=model`) : titres, listes, tableaux et pages numérisées. Si le modèle ne peut pas
  le lire, la lecture simple prend le relais (texte seul) et le suivi le dit. `QA_PDF_READER=docling`
  confie les PDF aux modèles locaux de Docling (image construite avec `WITH_DOCLING=true`).
- **Word, PowerPoint, HTML** : lus par Docling, qui en reprend la structure sans aucun modèle.
  Sans Docling, lecture simple.
- **Markdown et texte brut** : déjà du texte, lus tels quels.

Découpage en passages : tous les documents passent par le découpeur de Docling (`HybridChunker`).
Il suit la structure du document (paragraphes, listes, tableaux) plutôt que la taille du texte,
réunit les petits éléments d'une même section, et répète l'en-tête d'un tableau coupé dans chaque
passage. Le découpeur part du Markdown du document, quel que soit son lecteur, et en reprend le
texte tel quel. Sans Docling, le Markdown est découpé ici (`chunk_document`).
"""

from __future__ import annotations

import hashlib
import html.parser
import io
import logging
import os
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from .config import Settings
from .template import slugify

log = logging.getLogger(__name__)

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^(```|~~~)")

SUPPORTED_EXTENSIONS = (".md", ".markdown", ".txt", ".docx", ".pdf", ".pptx", ".html", ".htm")
# Formats dont Docling reprend la structure sans modèle. Les PDF ont leur propre lecteur.
DOCLING_EXTENSIONS = (".docx", ".pptx", ".html", ".htm")
# Langues à alphabet latin : un seul modèle de reconnaissance de caractères les lit toutes.
_LATIN_LANGUAGES = frozenset("fr en es de it pt nl ca da sv no fi pl cs ro hu tr".split())
# Une section sans titre exploitable (PDF, texte brut) est découpée à cette taille.
FALLBACK_SECTION_CHARS = 6000
CHUNK_CHARS = 1200
CHUNK_MIN_CHARS = 200
# Découpage par Docling : taille d'un passage en tokens estimés (quatre caractères par token),
# soit la même taille que `CHUNK_CHARS`.
CHUNK_TOKENS = CHUNK_CHARS // 4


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
    # Phrase qui situe le passage dans son document, écrite par le modèle à l'ingestion (vide sinon).
    context: str = ""

    @property
    def located(self) -> str:
        """Le passage précédé de son document et de ses titres."""
        return f"{self.filename} > {self.path}\n{self.text}" if self.path else f"{self.filename}\n{self.text}"

    @property
    def searchable(self) -> str:
        """Texte indexé (mots et vecteur) : titres, phrase de contexte, puis le passage."""
        if not self.context:
            return self.located
        head, _, body = self.located.partition("\n")
        return f"{head}\n{self.context}\n{body}"

    @property
    def key(self) -> str:
        """Empreinte du passage sans sa phrase de contexte : clé sous laquelle celle-ci est gardée."""
        return hashlib.sha1(self.located.encode("utf-8")).hexdigest()  # noqa: S324 - clé de cache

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
        raise DocumentError(
            "Ce PDF ne contient pas de texte (pages numérisées) et la reconnaissance de caractères "
            "n'est pas disponible sur ce worker. Chargez une version texte."
        )
    return "\n\n".join(f"## Page {number}\n\n{text}" for number, text in enumerate(pages, 1) if text)


class _HtmlText(html.parser.HTMLParser):
    """Lecture simple d'une page HTML : titres, paragraphes, listes et lignes de tableau."""

    _SKIP = {"script", "style", "head", "noscript", "template"}
    _BLOCK = {"p", "div", "section", "article", "br", "tr", "table", "ul", "ol", "header", "footer", "main"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(self._skip - 1, 0)
        elif re.fullmatch(r"h[1-6]", tag) or tag in ("p", "table", "ul", "ol"):
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _html_to_markdown(data: bytes) -> str:
    parser = _HtmlText()
    parser.feed(_decode(data))
    lines = [line.strip() for line in "".join(parser.parts).splitlines()]
    return "\n".join(lines)


def _simple_text(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith(".docx"):
        return _docx_to_markdown(data)
    if name.endswith(".pdf"):
        return _pdf_to_text(data)
    if name.endswith((".html", ".htm")):
        return _html_to_markdown(data)
    if name.endswith(".pptx"):
        raise DocumentError(
            "La lecture des fichiers PowerPoint demande Docling, qui n'est pas disponible sur ce worker. "
            "Exportez la présentation en PDF et rechargez-la."
        )
    if name.endswith((".md", ".markdown", ".txt")):
        return _decode(data)
    raise DocumentError(
        f"Format non pris en charge : {filename}. Formats lus : Markdown, texte, Word (.docx), PDF, PowerPoint (.pptx), HTML."
    )


def _finish(filename: str, text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()
    if len(text) < 40:
        raise DocumentError(f"Le document « {filename} » est vide ou presque : rien à analyser.")
    return text


def to_markdown(filename: str, data: bytes) -> str:
    """Texte Markdown d'un document par la lecture simple. Lève `DocumentError` s'il est illisible ou vide."""
    return _finish(filename, _simple_text(filename, data))


# -- lecture par Docling ----------------------------------------------------------


class DoclingUnavailable(RuntimeError):
    """Docling n'est pas installé sur ce worker."""


def ocr_languages(codes: tuple[str, ...]) -> list[str]:
    """Langue donnée à RapidOCR, qui n'en lit qu'une par passage : le modèle « latin » couvre le
    français, l'anglais et les autres langues à alphabet latin ; sinon la première langue demandée."""
    if not codes or all(code in _LATIN_LANGUAGES for code in codes):
        return ["latin"]
    return [f"iso:{codes[0]}"]


@lru_cache(maxsize=2)
def _docling_converter(ocr: bool, languages: tuple[str, ...]) -> Any:
    """Convertisseur Docling (modèles chargés une fois par processus)."""
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        raise DoclingUnavailable(str(exc)) from exc
    options = PdfPipelineOptions(do_ocr=ocr, do_table_structure=True)
    # Modèles téléchargés à la construction de l'image : aucun téléchargement à l'exécution.
    artifacts = os.environ.get("DOCLING_ARTIFACTS_PATH", "").strip()
    if artifacts:
        options.artifacts_path = artifacts
    if ocr:
        options.ocr_options = RapidOcrOptions(lang=ocr_languages(languages))
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


@lru_cache(maxsize=1)
def _structure_converter() -> Any:
    """Convertisseur Docling des formats à structure déclarée (Word, PowerPoint, HTML) :
    le document est construit directement depuis le fichier, sans modèle."""
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.document_converter import DocumentConverter
    except ImportError as exc:
        raise DoclingUnavailable(str(exc)) from exc
    return DocumentConverter(allowed_formats=[InputFormat.DOCX, InputFormat.PPTX, InputFormat.HTML])


def _convert(converter: Any, filename: str, data: bytes) -> Any:
    from docling.datamodel.base_models import DocumentStream

    return converter.convert(DocumentStream(name=filename, stream=io.BytesIO(data))).document


_LIST_ITEM = re.compile(r"^\s*(?:([-*+])|(\d+[.)]))\s+(.*)$")
_TABLE_RULE = re.compile(r"\s*\|?[\s:|-]+\|?\s*")


def _table_rows(block: str) -> list[list[str]]:
    rows = []
    for line in block.splitlines():
        if _TABLE_RULE.fullmatch(line) and "-" in line:
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        rows.append(cells)
    return rows


def markdown_document(markdown: str) -> Any:
    """Document Docling d'un texte Markdown : titres, paragraphes, listes, tableaux, blocs de code.

    Le texte de chaque élément est repris tel quel (mise en forme en ligne comprise) : un passage
    cite le document mot pour mot. Lève `DoclingUnavailable` si `docling-core` n'est pas installé."""
    try:
        from docling_core.types.doc import DocItemLabel, DoclingDocument, TableCell, TableData
    except ImportError as exc:
        raise DoclingUnavailable(str(exc)) from exc
    document = DoclingDocument(name="document")
    block: list[str] = []
    code: list[str] | None = None

    def flush() -> None:
        text = "\n".join(block).strip()
        block.clear()
        if not text:
            return
        lines = text.splitlines()
        if _is_table(text):
            rows = _table_rows(text)
            width = max((len(row) for row in rows), default=0)
            if rows and width:
                cells = [
                    TableCell(
                        text=(row[c] if c < len(row) else ""),
                        start_row_offset_idx=r,
                        end_row_offset_idx=r + 1,
                        start_col_offset_idx=c,
                        end_col_offset_idx=c + 1,
                        column_header=r == 0,
                    )
                    for r, row in enumerate(rows)
                    for c in range(width)
                ]
                document.add_table(data=TableData(table_cells=cells, num_rows=len(rows), num_cols=width))
                return
        if _LIST_ITEM.match(lines[0]):
            group = document.add_list_group()
            items: list[tuple[bool, str, str]] = []
            for line in lines:
                match = _LIST_ITEM.match(line)
                if match:
                    items.append((bool(match.group(2)), match.group(1) or match.group(2), match.group(3).strip()))
                elif items:  # suite d'un élément sur la ligne suivante
                    enumerated, marker, body = items[-1]
                    items[-1] = (enumerated, marker, f"{body} {line.strip()}")
            for enumerated, marker, body in items:
                document.add_list_item(text=body, enumerated=enumerated, marker=marker, parent=group)
            return
        document.add_text(label=DocItemLabel.TEXT, text=text)

    for line in markdown.splitlines():
        if _FENCE.match(line.strip()):
            if code is None:
                flush()
                code = []
            else:
                document.add_code(text="\n".join(code))
                code = None
            continue
        if code is not None:
            code.append(line)
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            document.add_heading(heading.group(2).strip(), level=len(heading.group(1)))
        elif not line.strip():
            flush()
        else:
            block.append(line)
    if code:
        document.add_code(text="\n".join(code))
    flush()
    return document


def markdown_pieces(markdown: str) -> list[dict]:
    """Passages d'un texte Markdown, découpé par Docling d'après sa structure. Lève
    `DoclingUnavailable` si Docling n'est pas installé."""
    return docling_pieces(markdown_document(markdown))


@lru_cache(maxsize=1)
def _docling_chunker() -> Any:
    """Découpeur de Docling, réglé pour des passages de la taille de `CHUNK_CHARS`.

    Les tokens sont estimés à quatre caractères : le modèle d'embeddings est derrière la
    passerelle, son vrai découpage en tokens n'est pas connu ici, et aucun modèle n'est à
    télécharger. Les tableaux sont rendus en Markdown, l'en-tête répété dans chaque passage."""
    try:
        from docling_core.transforms.chunker.hierarchical_chunker import ChunkingDocSerializer, ChunkingSerializerProvider
        from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
        from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
        from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
    except ImportError as exc:
        raise DoclingUnavailable(str(exc)) from exc

    class EstimatedTokenizer(BaseTokenizer):
        def count_tokens(self, text: str) -> int:
            return (len(text) + 3) // 4

        def get_max_tokens(self) -> int:
            return CHUNK_TOKENS

        def get_tokenizer(self) -> Any:
            return self.count_tokens

    class MarkdownTables(ChunkingSerializerProvider):
        def get_serializer(self, doc: Any) -> Any:
            return ChunkingDocSerializer(doc=doc, table_serializer=MarkdownTableSerializer())

    return HybridChunker(tokenizer=EstimatedTokenizer(), serializer_provider=MarkdownTables())


def docling_pieces(document: Any) -> list[dict]:
    """Passages d'un document Docling : `[{"headings": [titres, du plus haut au plus proche], "text"}]`."""
    pieces = []
    for chunk in _docling_chunker().chunk(dl_doc=document):
        text = (chunk.text or "").strip()
        if text:
            pieces.append({"headings": [str(title) for title in chunk.meta.headings or []], "text": text})
    return pieces


def _docling_to_markdown(settings: Settings, filename: str, data: bytes) -> tuple[str, dict]:
    """Lecture par Docling : les PDF par ses modèles locaux, les autres formats sans modèle."""
    if filename.lower().endswith(".pdf"):
        converter = _docling_converter(settings.qa_ocr, settings.qa_ocr_languages)
    else:
        converter = _structure_converter()
    document = _convert(converter, filename, data)
    markdown = document.export_to_markdown(image_placeholder="")
    info = {
        "pages": len(getattr(document, "pages", None) or {}),
        "tables": len(getattr(document, "tables", None) or []),
    }
    return markdown, info


def _pdf_pages(data: bytes) -> tuple[int, int]:
    """(pages, pages sans couche de texte) d'un PDF ; (0, 0) s'il ne se laisse pas ouvrir ici."""
    try:
        from pypdf import PdfReader

        pages = PdfReader(io.BytesIO(data)).pages
        return len(pages), sum(1 for page in pages if not (page.extract_text() or "").strip())
    except Exception:  # noqa: BLE001 - simple décompte : le lecteur dira si le fichier est illisible
        return 0, 0


def _pieces_of(filename: str, markdown: str) -> list[dict]:
    """Passages du Markdown par le découpeur de Docling ; vide s'il n'est pas disponible ou échoue."""
    try:
        return markdown_pieces(markdown)
    except DoclingUnavailable:
        return []
    except Exception as exc:  # noqa: BLE001 - le Markdown reste découpable ici
        log.warning("Découpage par Docling impossible pour %s (%s: %s).", filename, type(exc).__name__, " ".join(str(exc).split())[:300])
        return []


def read_document(settings: Settings, filename: str, data: bytes, cache: Any = None) -> tuple[str, dict]:
    """Texte Markdown d'un document et la façon dont il a été lu.

    Rend `(texte, {"reader": "model" | "docling" | "simple", "ocr", "pages", "tables", "fallback",
    "pieces", "usage", ...})`. `fallback` dit pourquoi la lecture simple a remplacé le lecteur
    prévu ; `pieces` porte les passages découpés par Docling (vide s'il n'est pas disponible :
    `chunk_document` découpe alors le Markdown) ; `usage` compte les tokens du modèle de lecture.
    `cache` garde les lots de pages déjà transcrits d'un PDF (`qa_pdf.TextCache`). Lève
    `DocumentError` si le document est illisible, vide ou trop long."""
    name = filename.lower()
    meta: dict = {"reader": "simple", "ocr": False, "pages": 0, "tables": 0, "fallback": "", "pieces": [], "usage": {}}
    scanned = 0
    is_pdf = name.endswith(".pdf")
    if is_pdf:
        meta["pages"], scanned = _pdf_pages(data)
        if meta["pages"] > settings.qa_max_pages:
            raise DocumentError(
                f"Le document « {filename} » compte {meta['pages']} pages : la limite est de {settings.qa_max_pages}. "
                "Chargez-le en plusieurs parties."
            )
    text = ""
    if is_pdf and settings.qa_pdf_reader == "model":
        from . import qa_pdf

        try:
            text, info = qa_pdf.read_pdf(settings, filename, data, cache)
            meta.update(reader="model", pages=info["pages"], usage=info.pop("usage", {}), model=info)
        except qa_pdf.PdfReadError as exc:
            meta["fallback"] = str(exc)
        if meta["reader"] == "model" and len(text.strip()) < 40:
            raise DocumentError(f"Le document « {filename} » ne contient pas de texte lisible.")
    elif settings.qa_docling and name.endswith(DOCLING_EXTENSIONS) or is_pdf and settings.qa_pdf_reader == "docling":
        try:
            text, info = _docling_to_markdown(settings, filename, data)
            meta.update(reader="docling", pages=info["pages"] or meta["pages"], tables=info["tables"])
            meta["ocr"] = bool(is_pdf and settings.qa_ocr and scanned)
        except DoclingUnavailable:
            meta["fallback"] = "Docling n'est pas installé sur ce worker"
        except Exception as exc:  # noqa: BLE001 - un document que Docling refuse reste lisible simplement
            log.warning("Docling a échoué sur %s (%s: %s).", filename, type(exc).__name__, " ".join(str(exc).split())[:300])
            meta["fallback"] = f"Docling a échoué ({type(exc).__name__})"
        if meta["reader"] == "docling" and len(text.strip()) < 40:
            raise DocumentError(
                f"Le document « {filename} » ne contient pas de texte lisible"
                + (", même par reconnaissance de caractères." if settings.qa_ocr else " (reconnaissance de caractères désactivée).")
            )
    if meta["reader"] == "simple":
        text = _simple_text(filename, data)
    text = _finish(filename, text)
    if settings.qa_docling:
        meta["pieces"] = _pieces_of(filename, text)
    return text, meta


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


def _is_table(paragraph: str) -> bool:
    lines = paragraph.splitlines()
    return len(lines) >= 2 and all(line.lstrip().startswith("|") for line in lines)


def _split_table(table: str, limit: int) -> list[str]:
    """Coupe un tableau Markdown entre deux lignes, jamais au milieu d'une, et répète son en-tête."""
    lines = table.splitlines()
    separator = len(lines) > 1 and re.fullmatch(r"\s*\|[\s:|-]+\|?\s*", lines[1]) is not None
    header = lines[:2] if separator else []
    rows = lines[2:] if separator else lines
    parts: list[str] = []
    current: list[str] = []
    size = sum(len(line) + 1 for line in header)
    for row in rows:
        if current and size + len(row) + 1 > limit:
            parts.append("\n".join(header + current))
            current, size = [], sum(len(line) + 1 for line in header)
        current.append(row)
        size += len(row) + 1
    if current:
        parts.append("\n".join(header + current))
    return parts


def _split_by_size(text: str, limit: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) > limit and _is_table(paragraph):
            if current:
                parts.append("\n\n".join(current))
                current, size = [], 0
            parts += _split_table(paragraph, limit)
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


def document_context(filename: str, sections: list[DocSection]) -> str:
    """Le document entier, tel qu'il est joint aux appels qui en lisent une partie : identique
    d'un appel à l'autre, pour être relu depuis le cache de prompt."""
    body = "\n\n".join(f"## {section.title}\n\n{section.text}" for section in sections)
    return f"DOCUMENT ENTIER : {filename}\n\n<document>\n{body}\n</document>"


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


def _same_title(a: str, b: str) -> bool:
    return re.sub(r"[\W_]+", " ", a.lower()).strip() == re.sub(r"[\W_]+", " ", b.lower()).strip()


def chunks_from_pieces(doc_id: str, filename: str, role: str, sections: list[DocSection], pieces: list[dict]) -> list[Chunk]:
    """Passages découpés par Docling, rattachés aux sections du document.

    Un passage appartient à la section dont le titre figure parmi ses titres. Les passages se
    suivent dans l'ordre du document : la recherche de la section ne revient jamais en arrière, ce
    qui départage deux sections de même titre. Avant le premier titre reconnu, le passage va à la
    première section (le préambule)."""
    chunks: list[Chunk] = []
    current = 0
    for piece in pieces:
        headings = [str(title).strip() for title in piece.get("headings") or [] if str(title).strip()]
        found = next(
            (
                (index, depth)
                for index in range(current, len(sections))
                for depth, title in enumerate(headings)
                if _same_title(title, sections[index].title)
            ),
            None,
        )
        if found:
            current = found[0]
            headings = headings[found[1] + 1 :]
        section = sections[current]
        for text in _split_by_size(str(piece.get("text") or "").strip(), int(CHUNK_CHARS * 1.5)):
            if not text.strip():
                continue
            chunks.append(
                Chunk(
                    id=f"{doc_id}:{len(chunks)}",
                    doc_id=doc_id,
                    filename=filename,
                    role=role,
                    section_id=section.id,
                    section_title=section.title,
                    path=" > ".join([section.title, *(title for title in headings if not _same_title(title, section.title))]),
                    text=text,
                )
            )
    return chunks
