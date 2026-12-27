"""Agent QA : lecture d'un PDF par un modèle, par lots de pages.

Le PDF est envoyé tel quel au modèle (bloc `file`, par la passerelle LiteLLM : même code derrière
Bedrock, Anthropic ou OpenRouter), qui le transcrit en Markdown : titres, listes, tableaux, et le
texte des pages numérisées, qu'il voit en image.

Un PDF ne tient pas dans une réponse : c'est la longueur de la transcription qui limite un appel,
bien avant le nombre de pages acceptées en entrée. Il est donc découpé en lots de quelques pages
(`QA_PDF_BATCH_PAGES`), transcrits de front puis recollés dans l'ordre.

- **Réponse coupée** : le lot est recoupé en deux et relu, jusqu'à la page seule.
- **Reprise** : chaque lot transcrit est gardé (sur S3, avec le document) sous l'empreinte de ce
  qui a été envoyé. Une tâche rejouée ne paie que les lots qui manquent.
- **Coutures** : chaque lot reçoit aussi la page qui le précède, pour finir la phrase ou retrouver
  l'en-tête du tableau commencé avant lui. Le modèle marque chaque page transcrite
  (`<<<PAGE n>>>`) : la page de contexte, si elle est transcrite malgré la consigne, est écartée
  par le programme.
- **Titres** : les lots sont lus indépendamment. Pour que leurs niveaux de titres concordent,
  tous reçoivent le plan du document (ses signets, quand le PDF en a) et la même règle de
  niveaux, fondée sur la numérotation des titres.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from . import live, prompts, runctx
from .config import Settings
from .index import _complete, add_usage

log = logging.getLogger(__name__)

READ_WORKERS = 4
OUTLINE_LINES = 150
_MARK = re.compile(r"^[ \t]*<<<\s*PAGE\s+(\d+)\s*>>>[ \t]*$", re.MULTILINE | re.IGNORECASE)
_WRAP = re.compile(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", re.DOTALL)


class PdfReadError(RuntimeError):
    """Le modèle n'a pas pu lire le PDF : l'appelant passe à la lecture simple."""


class TextCache(Protocol):
    """Où sont gardés les lots déjà transcrits."""

    def get(self, key: str) -> str | None: ...

    def put(self, key: str, text: str) -> None: ...


def page_batches(pages: int, size: int) -> list[tuple[int, int]]:
    """Lots de pages `(première, dernière)`, numérotées à partir de 1."""
    size = max(1, size)
    return [(start, min(start + size - 1, pages)) for start in range(1, pages + 1, size)]


def outline_of(reader: Any) -> list[tuple[int, str]]:
    """Plan du document d'après ses signets : `[(niveau à partir de 1, titre)]`, vide s'il n'en a pas."""
    found: list[tuple[int, str]] = []

    def walk(items: Any, level: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
            else:
                title = " ".join(str(getattr(item, "title", "") or "").split())
                if title:
                    found.append((level, title[:160]))

    try:
        walk(reader.outline, 1)
    except Exception:  # noqa: BLE001 - des signets abîmés ne doivent pas empêcher la lecture
        return []
    return found[:OUTLINE_LINES]


def subset(reader: Any, first: int, last: int) -> bytes:
    """Un PDF fait des seules pages `first` à `last` (numérotées à partir de 1)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for number in range(first, last + 1):
        writer.add_page(reader.pages[number - 1])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def keep_pages(text: str, first: int, last: int) -> tuple[str, int]:
    """Texte des pages `first` à `last` d'une transcription marquée page par page.

    Rend `(texte sans les marques, nombre de pages attendues sans marque)`. Ce qui est marqué d'une
    autre page (la page de contexte) est écarté. Sans aucune marque, toute la réponse est gardée."""
    wrapped = _WRAP.match(text.strip())
    text = wrapped.group(1) if wrapped else text
    marks = list(_MARK.finditer(text))
    if not marks:
        return text.strip(), last - first + 1
    kept: list[str] = []
    seen: set[int] = set()
    lead = text[: marks[0].start()].strip()
    if lead and first <= int(marks[0].group(1)) <= last:
        kept.append(lead)  # suite de la page précédente, placée avant la première marque
    for position, mark in enumerate(marks):
        number = int(mark.group(1))
        end = marks[position + 1].start() if position + 1 < len(marks) else len(text)
        body = text[mark.end() : end].strip()
        if first <= number <= last:
            seen.add(number)
            if body:
                kept.append(body)
    return "\n\n".join(kept), last - first + 1 - len(seen)


def _question(filename: str, pages: int, first: int, last: int, lead: bool, outline: list[tuple[int, str]]) -> str:
    lines = [f"Document : {filename} ({pages} pages)."]
    if lead:
        lines.append(
            f"Le fichier joint contient les pages {first - 1} à {last}. La page {first - 1} n'est jointe que pour le "
            f"contexte : ne la transcris pas. Transcris les pages {first} à {last}."
            if last > first
            else f"Le fichier joint contient les pages {first - 1} et {first}. La page {first - 1} n'est jointe que pour "
            f"le contexte : ne la transcris pas. Transcris la page {first}."
        )
    else:
        lines.append(f"Le fichier joint contient les pages {first} à {last}. Transcris-les toutes." if last > first else f"Le fichier joint contient la page {first}. Transcris-la.")
    if outline:
        lines.append("\nPlan du document (ses signets), pour donner à chaque titre son niveau :")
        lines += [f"{'  ' * (level - 1)}- {title}" for level, title in outline]
    return "\n".join(lines)


def _read_range(
    settings: Settings,
    filename: str,
    reader: Any,
    pages: int,
    first: int,
    last: int,
    outline: list[tuple[int, str]],
    system: str,
    cache: TextCache | None,
    source: bytes,
) -> tuple[str, dict, dict]:
    """Transcription des pages `first` à `last`. Rend `(texte, usage, {"calls", "cached", "split", "cut", "unmarked"})`."""
    lead = first > 1
    data = subset(reader, first - 1 if lead else first, last)
    question = _question(filename, pages, first, last, lead, outline)
    tally = {"calls": 0, "cached": 0, "split": 0, "cut": 0, "unmarked": 0}
    digest = hashlib.sha1(  # noqa: S324 - clé de cache
        b"\x00".join([settings.label_of(settings.llm_model_reader).encode(), system.encode(), question.encode(), source])
    ).hexdigest()
    key = f"{first:04d}-{last:04d}-{digest[:16]}.md"
    saved = cache.get(key) if cache else None
    if saved is not None:
        tally["cached"] = 1
        return saved, {}, tally

    limit = settings.llm_max_tokens
    raw, counts = _complete(
        settings,
        settings.llm_model_reader,
        system,
        question,
        limit,
        "lecture du PDF",
        reasoning="none",
        files=[(f"pages-{first}-{last}.pdf", "application/pdf", data)],
    )
    tally["calls"] = 1
    usage: dict = dict(counts)
    if counts.get("outputTokens", 0) >= limit:
        if last > first:
            # Réponse coupée : la fin du lot manque. Le lot est relu en deux moitiés.
            middle = (first + last) // 2
            live.status(f"« {filename} » : pages {first} à {last}, transcription trop longue, lot recoupé en deux", level="warn")
            parts = []
            tally["split"] = 1
            for start, end in ((first, middle), (middle + 1, last)):
                text, more, sub = _read_range(settings, filename, reader, pages, start, end, outline, system, cache, source)
                parts.append(text)
                add_usage(usage, more)
                for name, value in sub.items():
                    tally[name] += value
            return "\n\n".join(part for part in parts if part), usage, tally
        tally["cut"] = 1
        live.status(f"« {filename} » : la page {first} est trop dense pour une réponse, sa fin manque", level="warn")
    text, unmarked = keep_pages(raw, first, last)
    tally["unmarked"] = unmarked if _MARK.search(raw) else 0
    if cache and not tally["cut"]:
        cache.put(key, text)
    return text, usage, tally


def read_pdf(settings: Settings, filename: str, data: bytes, cache: TextCache | None = None) -> tuple[str, dict]:
    """Transcription Markdown d'un PDF par le modèle de lecture.

    Rend `(texte, {"pages", "batches", "calls", "cached", "split", "cut", "unmarked", "usage"})`.
    Lève `PdfReadError` si le PDF ne s'ouvre pas ou si le modèle ne répond pas."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
    except Exception as exc:
        raise PdfReadError(f"PDF illisible ({type(exc).__name__})") from exc
    if not pages:
        raise PdfReadError("PDF sans page")
    outline = outline_of(reader)
    # Empreinte du fichier d'origine : la clé d'un lot ne dépend pas de la façon dont ses pages sont réécrites.
    source = hashlib.sha1(data).digest()  # noqa: S324 - clé de cache
    system = prompts.render(prompts.QA_PDF_READ)
    ranges = page_batches(pages, settings.qa_pdf_batch_pages)
    live.status(
        f"« {filename} » : {pages} page(s) transcrites par le modèle"
        + (f" en {len(ranges)} lots" if len(ranges) > 1 else "")
        + (", plan du document fourni" if outline else "")
    )

    def work(span: tuple[int, int]) -> tuple[str, dict, dict]:
        return _read_range(settings, filename, reader, pages, span[0], span[1], outline, system, cache, source)

    try:
        with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
            results = list(pool.map(runctx.carry(work), ranges))
    except Exception as exc:
        log.warning("Lecture du PDF %s par le modèle impossible (%s: %s).", filename, type(exc).__name__, " ".join(str(exc).split())[:300])
        raise PdfReadError(f"le modèle n'a pas pu lire le PDF ({type(exc).__name__})") from exc

    usage: dict = {}
    info: dict = {"pages": pages, "batches": len(ranges), "calls": 0, "cached": 0, "split": 0, "cut": 0, "unmarked": 0}
    for _, counts, tally in results:
        add_usage(usage, counts)
        for name, value in tally.items():
            info[name] += value
    info["usage"] = usage
    return "\n\n".join(text for text, _, _ in results if text.strip()), info
