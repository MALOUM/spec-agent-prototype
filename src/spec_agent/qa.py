"""Agent QA : d'une spécification aux cas de test Gherkin, en deux étapes.

1. **Exigences** (`extract_requirements`) : la spécification chargée est lue section par section
   et toutes ses exigences sont relevées, chacune avec l'extrait qui la fonde. Des documents de
   contexte (règles métier, normes, existant) peuvent les **affiner** (`refine_requirements`) :
   les passages utiles sont retrouvés par la recherche de `qa_rag`.
2. **Cas de test** (`generate_tests`) : pour chaque exigence choisie par l'utilisateur, l'agent
   retrouve les passages qui la concernent, dresse la liste des points à couvrir (nominal,
   limites, classes d'équivalence, erreurs…), écrit les scénarios Gherkin, puis vérifie que chaque
   point est couvert par un scénario valide et complète ce qui manque.

Tout est rangé sur S3 sous `qa/<campagne>/` ; l'API y lit les résultats.
"""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from strands import Agent

from . import agent as agent_mod
from . import failures, live, prompts, qa_extract, qa_rag, qa_store, runctx, tracing
from .config import Settings
from .index import _complete, add_usage, parse_json
from .qa_docs import (
    Chunk,
    DocSection,
    DocumentError,
    chunk_document,
    chunks_from_pieces,
    read_document,
    split_sections,
)
from .qa_extract import (  # noqa: F401 - noms gardés ici pour les appelants et les tests
    EXTRACT_GROUP_CHARS,
    EXTRACT_MIN_CHARS,
    IN_CONTEXT,
    MAP_REDUCE,
    MAX_REQUIREMENTS,
    PRIORITIES,
    SINGLE_PASS,
    TYPES,
    ModelOutputError,
    TruncatedAnswer,
    _clean,
    _extract_group,
    _halves,
    _squash,
    choose_mode,
    group_sections,
    number_requirements,
    split_text,
)
from .qa_gherkin import GherkinError, ParsedFeature, parse_feature
from .storage import Storage
from .tracing import observe

EXTRACT_WORKERS = 4
REFINE_BATCH = 5
REFINE_WORKERS = 4
MAX_COVERAGE_POINTS = 24

POINT_TYPES = ("nominal", "alternatif", "equivalence", "limite", "regle", "erreur", "securite", "etat", "donnees")
KIND_TAGS = ("nominal", "alternatif", "limite", "erreur", "regle", "securite", "donnees", "equivalence", "etat")

_COVERAGE_TAG = re.compile(r"^@C(\d+)$", re.IGNORECASE)
_PASSAGE_TAG = re.compile(r"^@P(\d+)$", re.IGNORECASE)
_REQ_ID = re.compile(r"^EX-\d{3,4}$")


def prefix_of(campaign_id: str) -> str:
    return f"qa/{campaign_id}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def reported(campaign_id: str, step: str, scope: str = "") -> Iterator[None]:
    """Note la cause lisible d'un échec avec la campagne (Redis puis S3), comme pour un run."""
    try:
        yield
    except Exception as exc:
        try:
            body = {**failures.explain(exc), "step": step, "at": _now()}
            if isinstance(exc, (DocumentError, qa_store.StoreError)):
                body.update(message=str(exc), hint="", detail="")
            live.remember_failure(campaign_id, body, scope)
            key = f"{prefix_of(campaign_id)}/errors/{scope}.json" if scope else f"{prefix_of(campaign_id)}/error.json"
            from .config import load_settings

            Storage(load_settings()).put_json(key, body)
        except Exception:  # noqa: BLE001, S110 - l'erreur d'origine doit rester celle de la tâche
            pass
        raise


# -- documents et index ---------------------------------------------------------------


def ingest_documents(
    settings: Settings,
    storage: Storage,
    campaign_id: str,
    documents: list[dict],
    store: qa_store.ChunkStore | None = None,
    language: str = "",
) -> qa_rag.RagIndex:
    """Lit chaque document, le découpe, situe ses passages, puis les range dans la base de la campagne.

    `documents` : [{"id", "key", "filename", "role"}] avec `role` = "spec" ou "context".
    Un document déjà lu n'est pas relu, un passage déjà situé n'est pas redemandé au modèle et un
    document inchangé n'est pas réécrit en base.
    """
    prefix = prefix_of(campaign_id)
    store = store or qa_store.open_store(settings)
    chunks: list[Chunk] = []
    usage: dict = {}
    for document in documents:
        doc_prefix = f"{prefix}/documents/{document['id']}"
        sections_key = f"{doc_prefix}/sections.json"
        pieces_key = f"{doc_prefix}/pieces.json"
        if storage.exists(sections_key):
            sections = [DocSection(**item) for item in storage.get_json(sections_key)["sections"]]
        else:
            live.status(f"Lecture de « {document['filename']} »")
            markdown, reading = read_document(
                settings, document["filename"], storage.get_bytes(document["key"]), cache=_StoredTexts(storage, f"{doc_prefix}/pdf")
            )
            add_usage(usage, reading.pop("usage", None) or {})
            if reading.get("fallback"):
                live.status(f"« {document['filename']} » : lecture simple ({reading['fallback']})", level="warn")
            if reading.get("ocr"):
                live.status(f"« {document['filename']} » : pages numérisées lues par reconnaissance de caractères")
            sections = split_sections(markdown)
            if not sections:
                raise DocumentError(f"Le document « {document['filename']} » ne contient aucun texte exploitable.")
            # Passages découpés par Docling d'après la structure du document ; sans Docling, le
            # Markdown est découpé ici.
            pieces = reading.pop("pieces", None) or []
            reading["chunker"] = "docling" if pieces else "simple"
            if pieces:
                storage.put_json(pieces_key, {"pieces": pieces})
            storage.put_text(f"{doc_prefix}/text.md", markdown)
            storage.put_json(f"{doc_prefix}/meta.json", {"filename": document["filename"], **reading})
            storage.put_json(
                sections_key,
                {
                    "doc_id": document["id"],
                    "filename": document["filename"],
                    "role": document["role"],
                    "chars": len(markdown),
                    "sections": [section.to_dict() for section in sections],
                },
            )
        pieces = storage.get_json(pieces_key).get("pieces") if storage.exists(pieces_key) else None
        found = chunks_from_pieces(document["id"], document["filename"], document["role"], sections, pieces) if pieces else []
        found = found or chunk_document(document["id"], document["filename"], document["role"], sections)
        if settings.qa_chunk_context:
            add_usage(usage, _situate(settings, storage, doc_prefix, document, sections, found, language or settings.language))
        chunks += found
    situated = sum(1 for chunk in chunks if chunk.context)
    live.status(
        f"Passages enregistrés en base : {len(chunks)} dans {len(documents)} document(s)"
        + (f", dont {situated} situé(s) dans leur document" if situated else "")
    )
    index = qa_rag.build_index(settings, store, campaign_id, chunks)
    index.usage = usage
    if index.embedding_error:
        live.status("Embeddings indisponibles : la recherche se fera sur les mots seulement.", level="warn")
    # Ce que l'API affiche de l'ingestion (elle ne lit pas la table des passages).
    storage.put_json(
        f"{prefix}/ingest.json",
        {
            "mode": index.mode,
            "chunks": len(chunks),
            "situated": situated,
            "embedding_model": index.embedding_model,
            "embedding_error": index.embedding_error,
            **document_readings(storage, campaign_id, documents),
        },
    )
    return index


class _StoredTexts:
    """Textes gardés sur S3 sous un préfixe : les lots de pages d'un PDF déjà transcrits."""

    def __init__(self, storage: Storage, prefix: str) -> None:
        self._storage, self._prefix = storage, prefix

    def get(self, key: str) -> str | None:
        path = f"{self._prefix}/{key}"
        return self._storage.get_text(path) if self._storage.exists(path) else None

    def put(self, key: str, text: str) -> None:
        self._storage.put_text(f"{self._prefix}/{key}", text)


def _situate(
    settings: Settings, storage: Storage, doc_prefix: str, document: dict, sections: list[DocSection], chunks: list[Chunk], language: str
) -> dict:
    """Donne à chaque passage du document la phrase qui le situe (`qa_rag.contextualize`). Rend l'usage.

    Les phrases sont gardées sur S3 avec le document, par empreinte de passage : une nouvelle
    tâche ne redemande que celles qui manquent. Un document d'un seul passage n'a rien à situer,
    et un document trop long pour être joint à un appel garde ses seuls titres."""
    key = f"{doc_prefix}/contexts.json"
    saved = storage.get_json(key) if storage.exists(key) else {}
    contexts: dict[str, str] = dict(saved.get("contexts") or {}) if isinstance(saved, dict) else {}
    usage: dict = {}
    missing = [chunk for chunk in chunks if chunk.key not in contexts]
    if missing and len(chunks) > 1:
        if sum(len(section.text) for section in sections) > settings.qa_context_max_chars:
            live.status(f"« {document['filename']} » : trop long pour situer ses passages, ils gardent leurs titres", level="warn")
        else:
            live.status(f"« {document['filename']} » : {len(missing)} passage(s) à situer dans le document")
            fresh, usage = qa_rag.contextualize(settings, document["filename"], sections, missing, language)
            if len(fresh) < len(missing):
                live.status(
                    f"« {document['filename']} » : {len(missing) - len(fresh)} passage(s) sans phrase de contexte, indexés par leurs titres",
                    level="warn",
                )
            if fresh:
                contexts.update(fresh)
                storage.put_json(key, {"contexts": contexts})
    for chunk in chunks:
        chunk.context = contexts.get(chunk.key, "")
    return usage


def stored_documents(storage: Storage, campaign_id: str) -> list[dict]:
    """Documents déjà lus d'une campagne, retrouvés sur S3 (`sections.json` de chacun)."""
    prefix = f"{prefix_of(campaign_id)}/documents/"
    documents = []
    for key in sorted(storage.list_keys(prefix)):
        if key.endswith("/sections.json"):
            data = storage.get_json(key)
            documents.append({"id": data["doc_id"], "key": "", "filename": data["filename"], "role": data["role"]})
    return documents


def open_index(settings: Settings, storage: Storage, campaign_id: str) -> qa_rag.RagIndex:
    """Index d'une campagne déjà ingérée. Une campagne d'avant pgvector (passages sur S3 seulement)
    est rangée en base à partir de ses textes déjà lus, sans relire les originaux."""
    store = qa_store.open_store(settings)
    index = qa_rag.load_index(settings, store, campaign_id)
    if index.chunks:
        return index
    documents = stored_documents(storage, campaign_id)
    if not documents:
        raise DocumentError("Cette campagne n'a aucun document lu : relancez l'extraction des exigences.")
    live.status("Passages absents de la base : documents de la campagne rangés à nouveau")
    return ingest_documents(settings, storage, campaign_id, documents, store)


def document_readings(storage: Storage, campaign_id: str, documents: list[dict]) -> dict:
    """Comment chaque document a été lu (modèle, Docling ou lecture simple) et découpé."""
    readers: dict[str, str] = {}
    chunkers: dict[str, str] = {}
    ocr: list[str] = []
    for document in documents:
        key = f"{prefix_of(campaign_id)}/documents/{document['id']}/meta.json"
        meta = storage.get_json(key) if storage.exists(key) else {}
        readers[document["filename"]] = str(meta.get("reader") or "simple")
        chunkers[document["filename"]] = str(meta.get("chunker") or "simple")
        if meta.get("ocr"):
            ocr.append(document["filename"])
    return {"readers": readers, "chunkers": chunkers, "ocr_documents": ocr}


def _sections_of(storage: Storage, campaign_id: str, document: dict) -> list[DocSection]:
    data = storage.get_json(f"{prefix_of(campaign_id)}/documents/{document['id']}/sections.json")
    return [DocSection(**item) for item in data["sections"]]


# -- étape 1 : exigences -----------------------------------------------------------------


@observe(name="extraction des exigences", as_type="agent", capture_input=False, capture_output=False)
def extract_requirements(
    settings: Settings, storage: Storage, campaign_id: str, documents: list[dict], language: str, attempt: int = 0
) -> dict:
    """Étape 1 : relève toutes les exigences des documents de rôle « spec ».

    `attempt` : numéro de reprise de la tâche (0 la première fois), affiché dans le suivi."""
    language = language or settings.language
    prefix = prefix_of(campaign_id)
    specs = [document for document in documents if document["role"] == "spec"]
    if not specs:
        raise DocumentError("Aucune spécification à analyser : chargez le document principal.")
    usage: dict = {}
    found: list[dict] = []
    threshold = settings.qa_single_pass_max_chars
    extraction = {
        "mode": SINGLE_PASS,
        "chars": 0,
        "threshold": threshold,
        "passes": settings.qa_extract_passes,
        "groups": 0,
        "rechecked": 0,
        "recovered": 0,
        "candidates": 0,
        "merged": 0,
        "fallback": "",
    }
    with runctx.bind(campaign_id, "exigences", prompts=prompts.store(settings).resolve_all()):
        live.emit("scope_start", title="Extraction des exigences")
        if attempt:
            live.status(f"Nouvelle tentative ({attempt + 1}) après une erreur : les parties déjà lues sont gardées.", level="warn")
        try:
            index = ingest_documents(settings, storage, campaign_id, documents, language=language)
            add_usage(usage, index.usage)
            for document in specs:
                sections = _sections_of(storage, campaign_id, document)
                chars = sum(len(section.text) for section in sections)
                extraction["chars"] += chars
                mode = choose_mode(chars, threshold, settings.qa_context_max_chars)
                if mode == SINGLE_PASS:
                    items, counts, done = _single_pass(settings, storage, prefix, document, sections, language, extraction)
                    found += items
                    add_usage(usage, counts)
                    if not done:  # réponse coupée : lecture par parties, le document entier restant joint
                        mode = choose_mode(threshold + 1, threshold, max(settings.qa_context_max_chars, chars))
                if mode != SINGLE_PASS:
                    # Un document lu avec son plan seul l'emporte dans le résumé : c'est le mode le moins sûr.
                    extraction["mode"] = MAP_REDUCE if MAP_REDUCE in (mode, extraction["mode"]) else IN_CONTEXT
                    items, counts, tally = _map(
                        settings, storage, prefix, document, sections, language, in_context=mode == IN_CONTEXT
                    )
                    for name, value in tally.items():
                        extraction[name] += value
                    found += items
                    add_usage(usage, counts)
            found = qa_extract.dedupe(found)
            extraction["candidates"] = len(found)
            # Une règle peut sortir deux fois : de deux parties du document, ou de deux lectures qui
            # l'ont appuyée sur des phrases différentes.
            if (extraction["mode"] != SINGLE_PASS or extraction["recovered"]) and len(found) > 1:
                live.status(f"Consolidation : {len(found)} exigences relevées, recherche de celles qui se répètent")
                try:
                    found, details, counts = qa_extract.consolidate(settings, found, language)
                    add_usage(usage, counts)
                    extraction["merged"] = details["merged"]
                    live.status(
                        f"Consolidation : {details['compared']} exigence(s) comparée(s), {details['merged']} fusionnée(s)"
                    )
                except Exception as exc:  # noqa: BLE001 - les exigences relevées restent valables sans consolidation
                    extraction["fallback"] = "reduce_failed"
                    live.status(
                        f"Consolidation impossible ({type(exc).__name__}) : seuls les énoncés identiques ont été réunis.",
                        level="warn",
                    )
            requirements = number_requirements(found, deduplicate=False)
            if not requirements:
                raise DocumentError(
                    "Aucune exigence relevée dans ce document. Vérifiez qu'il s'agit bien d'une spécification."
                )
        except Exception as exc:
            live.emit("scope_end", ok=False, message=str(exc)[:300])
            raise
        live.emit("scope_end", ok=True)
    data = {
        "version": 1,
        "language": language,
        "model": settings.llm_model_label,
        "generated_at": _now(),
        "usage": usage,
        "extraction": extraction,
        "requirements": requirements,
    }
    storage.put_json(f"{prefix}/requirements.json", data)
    summary = {
        **summarize_requirements(requirements),
        "extraction_mode": extraction["mode"],
        "extraction": extraction,
        "chunks": len(index.chunks),
        "search_mode": index.mode,
        **document_readings(storage, campaign_id, documents),
    }
    tracing.annotate(output=summary, metadata={k: str(v) for k, v in usage.items()})
    return summary


def _single_pass(
    settings: Settings, storage: Storage, prefix: str, document: dict, sections: list[DocSection], language: str, extraction: dict
) -> tuple[list[dict], dict, bool]:
    """Document sous le seuil : un appel par lecture. Rend aussi `False` si la réponse est coupée (rien n'est gardé)."""
    passes = settings.qa_extract_passes
    digest = hashlib.sha256(
        "\x00".join([language, "single", str(passes), *(s.id + s.text for s in sections)]).encode()
    ).hexdigest()[:20]
    key = f"{prefix}/extract/{document['id']}-{digest}.json"
    saved = storage.get_json(key) if storage.exists(key) else None
    if isinstance(saved, dict) and isinstance(saved.get("items"), list):
        live.status(f"« {document['filename']} » : {len(saved['items'])} exigence(s), déjà lues")
        extraction["recovered"] += int(saved.get("recovered") or 0)
        return saved["items"], {}, True
    live.status(
        f"« {document['filename']} » : lu en un seul passage ({len(sections)} sections)"
        + (f", {passes} lectures" if passes > 1 else "")
    )
    try:
        items, counts, recovered = qa_extract.extract_single_pass(settings, document, sections, language)
    except TruncatedAnswer:
        extraction["fallback"] = "truncated"
        live.status(f"« {document['filename']} » : réponse trop longue pour un seul passage, lecture par parties", level="warn")
        return [], {}, False
    storage.put_json(key, {"items": items, "recovered": recovered})
    extraction["recovered"] += recovered
    live.status(
        f"« {document['filename']} » : {len(items)} exigence(s)"
        + (f", dont {recovered} retrouvée(s) à la relecture" if recovered else "")
    )
    return items, counts, True


def _map(
    settings: Settings,
    storage: Storage,
    prefix: str,
    document: dict,
    sections: list[DocSection],
    language: str,
    in_context: bool = False,
) -> tuple[list[dict], dict, dict]:
    """Document au-dessus du seuil : lu par groupes de sections. Rend (exigences, usage, décompte :
    `groups`, `rechecked` groupes relus, `recovered` exigences retrouvées par une lecture suivante).

    `in_context` : chaque appel reçoit le document entier avant sa portion. Le premier groupe est
    alors lu seul, pour écrire le cache de prompt que les suivants, lancés en parallèle, relisent."""
    groups = group_sections(sections)
    outline = [section.title for section in sections]
    whole = {section.id: section for section in sections}
    context = qa_extract.document_context(document, sections) if in_context else ""
    passes = settings.qa_extract_passes
    live.status(
        f"« {document['filename']} » : lu en {len(groups)} parties ({len(sections)} sections), "
        + ("le document entier joint à chacune" if in_context else "avec le plan du document")
        + (f", {passes} lectures par partie" if passes > 1 else "")
    )

    def work(group: list[DocSection]) -> tuple[list[dict], dict, int, int]:
        titles = ", ".join(dict.fromkeys(section.title for section in group))[:120]
        # Un groupe déjà lu (tentative précédente de la tâche) n'est pas redemandé au modèle.
        mode = "context" if in_context else "plan"
        digest = hashlib.sha256(
            "\x00".join([language, mode, str(passes), *(s.id + s.text for s in group)]).encode()
        ).hexdigest()[:20]
        key = f"{prefix}/extract/{document['id']}-{digest}.json"
        saved = storage.get_json(key) if storage.exists(key) else None
        if isinstance(saved, dict) and isinstance(saved.get("items"), list):
            live.status(f"{titles} : {len(saved['items'])} exigence(s), déjà lues")
            return saved["items"], {}, 0, int(saved.get("recovered") or 0)

        def read(note: str) -> tuple[list[dict], dict]:
            return _extract_group(settings, document, outline, group, language, whole, context=context, note=note)

        items, counts, recovered = qa_extract.read_passes(read, passes, whole, titles)
        rechecked = 0
        if passes == 1 and not items and sum(len(section.text) for section in group) >= qa_extract.RECHECK_MIN_CHARS:
            # Contrôle de complétude : une partie de cette taille sans exigence est relue une fois.
            rechecked = 1
            live.status(f"{titles} : aucune exigence, partie relue")
            items, more = read(qa_extract.RECHECK_NOTE)
            add_usage(counts, more)
        storage.put_json(key, {"items": items, "recovered": recovered})
        live.status(
            f"{titles} : {len(items)} exigence(s)" + (f", dont {recovered} retrouvée(s) à la relecture" if recovered else "")
        )
        return items, counts, rechecked, recovered

    found: list[dict] = []
    usage: dict = {}
    tally = {"groups": len(groups), "rechecked": 0, "recovered": 0}
    carried = runctx.carry(work)
    results = [carried(groups[0])] if in_context and groups else []
    with ThreadPoolExecutor(max_workers=EXTRACT_WORKERS) as pool:
        results += list(pool.map(carried, groups[len(results) :]))
    for items, counts, rechecked, recovered in results:
        found += items
        add_usage(usage, counts)
        tally["rechecked"] += rechecked
        tally["recovered"] += recovered
    return found, usage, tally


def summarize_requirements(requirements: list[dict]) -> dict:
    by_type: dict[str, int] = {}
    for requirement in requirements:
        by_type[requirement["type"]] = by_type.get(requirement["type"], 0) + 1
    return {
        "requirements": len(requirements),
        "refined": sum(1 for r in requirements if r.get("refined")),
        "not_testable": sum(1 for r in requirements if not r.get("testable", True)),
        "by_type": by_type,
    }


# -- affinage par les documents de contexte ------------------------------------------------


def _refine_batch(settings: Settings, index: qa_rag.RagIndex, batch: list[dict], language: str) -> tuple[list[dict], dict]:
    """Rend les exigences du lot, affinées quand un passage de contexte les précise."""
    usage: dict = {}
    blocks = []
    passages_by_req: dict[str, list[qa_rag.Passage]] = {}
    for requirement in batch:
        passages, _ = qa_rag.retrieve(settings, index, requirement, usage, keep=4, roles=("context",), advanced=False)
        passages_by_req[requirement["id"]] = passages
        if not passages:
            continue
        criteria = "\n".join(f"  - {c}" for c in requirement.get("criteria") or []) or "  (aucun)"
        blocks.append(
            f'<exigence id="{requirement["id"]}">\nTitre : {requirement["title"]}\nÉnoncé : {requirement["statement"]}\n'
            f"Critères d'acceptation :\n{criteria}\n{qa_rag.render_passages(passages)}\n</exigence>"
        )
    if not blocks:
        return batch, usage
    text, counts = _complete(
        settings, settings.llm_model, prompts.render(prompts.QA_REFINE, language=language), "\n\n".join(blocks), 6000, "affinage des exigences"
    )
    add_usage(usage, counts)
    try:
        decisions = {str(d.get("id")): d for d in parse_json(text).get("exigences") or [] if isinstance(d, dict)}
    except ValueError:
        return batch, usage  # réponse illisible : les exigences restent telles quelles
    refined = []
    for requirement in batch:
        decision = decisions.get(requirement["id"]) or {}
        statement = _clean(decision.get("enonce"), 1200)
        if str(decision.get("decision") or "").lower() != "affinee" or not statement:
            refined.append(requirement)
            continue
        by_ref = {p.ref: p for p in passages_by_req[requirement["id"]]}
        used = [by_ref[ref] for ref in decision.get("passages") or [] if ref in by_ref] if isinstance(decision.get("passages"), list) else []
        if not used:
            refined.append(requirement)  # pas de passage cité : l'affinage n'est pas fondé
            continue
        criteria = [_clean(c, 400) for c in decision.get("criteres") or [] if _clean(c, 400)] if isinstance(decision.get("criteres"), list) else []
        original = (requirement.get("refinement") or {}).get("original") or {
            "statement": requirement["statement"],
            "criteria": requirement.get("criteria") or [],
        }
        refined.append(
            {
                **requirement,
                "statement": statement,
                "criteria": (criteria or requirement.get("criteria") or [])[:12],
                "refined": True,
                "refinement": {
                    "note": _clean(decision.get("note"), 500),
                    "at": _now(),
                    "original": original,
                    "sources": [
                        {
                            "doc_id": p.chunk.doc_id,
                            "filename": p.chunk.filename,
                            "section_title": p.chunk.section_title,
                            "path": p.chunk.path,
                            "excerpt": p.chunk.text[:600],
                        }
                        for p in used
                    ],
                },
            }
        )
    return refined, usage


@observe(name="affinage des exigences", as_type="agent", capture_input=False, capture_output=False)
def refine_requirements(
    settings: Settings, storage: Storage, campaign_id: str, documents: list[dict], language: str
) -> dict:
    """Affine les exigences déjà extraites avec les documents de contexte de la campagne."""
    prefix = prefix_of(campaign_id)
    data = storage.get_json(f"{prefix}/requirements.json")
    language = language or data.get("language") or settings.language
    requirements: list[dict] = data["requirements"]
    with runctx.bind(campaign_id, "affinage", prompts=prompts.store(settings).resolve_all()):
        live.emit("scope_start", title="Affinage par les documents de contexte")
        try:
            index = ingest_documents(settings, storage, campaign_id, documents, language=language)
            if not index.has(("context",)):
                raise DocumentError("Aucun document de contexte à exploiter : chargez-en un d'abord.")
            batches = [requirements[i : i + REFINE_BATCH] for i in range(0, len(requirements), REFINE_BATCH)]
            usage: dict = dict(data.get("usage") or {})
            add_usage(usage, index.usage)
            result: list[dict] = []

            def work(batch: list[dict]) -> tuple[list[dict], dict]:
                items, counts = _refine_batch(settings, index, batch, language)
                changed = sum(1 for before, after in zip(batch, items) if before is not after)
                live.status(f"{batch[0]['id']} à {batch[-1]['id']} : {changed} exigence(s) affinée(s)")
                return items, counts

            with ThreadPoolExecutor(max_workers=REFINE_WORKERS) as pool:
                for items, counts in pool.map(runctx.carry(work), batches):
                    result += items
                    add_usage(usage, counts)
        except Exception as exc:
            live.emit("scope_end", ok=False, message=str(exc)[:300])
            raise
        live.emit("scope_end", ok=True)
    data.update(
        requirements=result,
        usage=usage,
        version=int(data.get("version", 1)) + 1,
        refined_at=_now(),
        retrieval_mode=index.mode,
    )
    storage.put_json(f"{prefix}/requirements.json", data)
    summary = summarize_requirements(result)
    tracing.annotate(output=summary)
    return summary


# -- étape 2 : cas de test -----------------------------------------------------------------


def _coverage_points(settings: Settings, requirement: dict, passages_text: str, language: str, instructions: str, usage: dict) -> tuple[list[dict], list[str]]:
    criteria = "\n".join(f"- {c}" for c in requirement.get("criteria") or []) or "(aucun critère explicite)"
    user = (
        f"Exigence {requirement['id']} : {requirement['title']}\n{requirement['statement']}\n\n"
        f"Critères d'acceptation :\n{criteria}\n\n"
        + (f"Consignes du testeur :\n{instructions}\n\n" if instructions else "")
        + f"Passages des documents :\n\n{passages_text}"
    )
    last_error: Exception | None = None
    for _ in range(2):
        text, counts = _complete(
            settings, settings.llm_model, prompts.render(prompts.QA_COVERAGE, language=language), user, 6000, "points à couvrir"
        )
        add_usage(usage, counts)
        try:
            data = parse_json(text)
        except ValueError as exc:
            last_error = exc
            continue
        points = []
        for item in data.get("points") or []:
            description = _clean(item.get("description") if isinstance(item, dict) else "", 500)
            if not description:
                continue
            kind = str(item.get("type") or "").strip().lower()
            points.append(
                {
                    "id": f"C{len(points) + 1}",
                    "type": kind if kind in POINT_TYPES else "nominal",
                    "description": description,
                    "passages": [str(p) for p in item.get("passages") or []][:6] if isinstance(item.get("passages"), list) else [],
                }
            )
            if len(points) >= MAX_COVERAGE_POINTS:
                break
        if points:
            hypotheses = [_clean(h, 400) for h in data.get("hypotheses") or [] if _clean(h, 400)] if isinstance(data.get("hypotheses"), list) else []
            return points, hypotheses[:10]
        last_error = ValueError("aucun point à couvrir")
    raise RuntimeError(f"Le modèle n'a pas dressé la liste des points à couvrir pour {requirement['id']} ({last_error}).")


def _writer_prompt(requirement: dict, points: list[dict], hypotheses: list[str], passages_text: str, instructions: str) -> str:
    criteria = "\n".join(f"- {c}" for c in requirement.get("criteria") or []) or "(aucun critère explicite)"
    lines = [
        f"Exigence {requirement['id']} : {requirement['title']}",
        requirement["statement"],
        "",
        "Critères d'acceptation :",
        criteria,
        "",
        "Points à couvrir (chacun par au moins un scénario) :",
        *[f"- {p['id']} [{p['type']}] {p['description']}" for p in points],
    ]
    if hypotheses:
        lines += ["", "Hypothèses (non précisées par les documents) :", *[f"- {h}" for h in hypotheses]]
    if instructions:
        lines += ["", "Consignes du testeur :", instructions]
    lines += ["", "Passages des documents :", "", passages_text, "", f"Commence par : Feature: {requirement['id']} - {requirement['title']}"]
    return "\n".join(lines)


def scenarios_from(feature: ParsedFeature, requirement_id: str, point_ids: set[str], passage_refs: set[str], start: int = 0) -> list[dict]:
    """Scénarios de l'arbre Gherkin, étiquettes de service (@C, @P) retirées et rangées à part."""
    scenarios = []
    for parsed in feature.scenarios:
        coverage, sources, tags = [], [], []
        for tag in parsed.tags + feature.tags:
            if match := _COVERAGE_TAG.match(tag):
                if f"C{match.group(1)}" in point_ids and f"C{match.group(1)}" not in coverage:
                    coverage.append(f"C{match.group(1)}")
            elif match := _PASSAGE_TAG.match(tag):
                if f"P{match.group(1)}" in passage_refs and f"P{match.group(1)}" not in sources:
                    sources.append(f"P{match.group(1)}")
            elif tag.lower() != f"@{requirement_id.lower()}" and tag not in tags and tag in parsed.tags:
                tags.append(tag)
        kind = next((tag[1:].lower() for tag in tags if tag[1:].lower() in KIND_TAGS), "nominal")
        # Le texte gardé ne porte que les étiquettes utiles dans Jira.
        body = parsed.gherkin.split("\n", 1)[1] if parsed.tags else parsed.gherkin
        gherkin = (" ".join(tags) + "\n" if tags else "") + body
        scenarios.append(
            {
                "id": f"{requirement_id}-T{start + len(scenarios) + 1:02d}",
                "name": parsed.name,
                "kind": kind,
                "outline": parsed.outline,
                "tags": tags,
                "coverage": coverage,
                "sources": sources,
                "gherkin": gherkin,
                "steps": parsed.steps,
                "problems": parsed.problems,
                "hypothesis": any(tag.lower() == "@hypothese" for tag in tags),
                "included": True,
                "edited": False,
            }
        )
    return scenarios


def _dedupe_names(scenarios: list[dict]) -> None:
    """Deux tests ne peuvent pas porter le même résumé dans Jira : le second est numéroté."""
    seen: dict[str, int] = {}
    for scenario in scenarios:
        key = scenario["name"].lower()
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            new_name = f"{scenario['name']} ({seen[key]})"
            scenario["gherkin"] = scenario["gherkin"].replace(f": {scenario['name']}", f": {new_name}", 1)
            scenario["name"] = new_name


def coverage_of(points: list[dict], scenarios: list[dict]) -> dict:
    valid = [s for s in scenarios if not s["problems"] and s.get("included", True)]
    covered = {point for s in valid for point in s["coverage"]}
    missing = [p["id"] for p in points if p["id"] not in covered]
    return {"total": len(points), "covered": len(points) - len(missing), "missing": missing}


def _review_prompt(points: list[dict], missing: list[str], invalid: list[dict], parse_error: str) -> str:
    lines = ["Ta réponse a été contrôlée."]
    if parse_error:
        lines += ["", f"Le fichier n'est pas du Gherkin valide : {parse_error}", "Réécris le fichier entier, corrigé."]
        return "\n".join(lines)
    if invalid:
        lines += ["", "Scénarios à corriger :", *[f"- « {s['name']} » : {' ; '.join(s['problems'])}" for s in invalid]]
    if missing:
        by_id = {p["id"]: p for p in points}
        lines += ["", "Points encore sans scénario :", *[f"- {pid} [{by_id[pid]['type']}] {by_id[pid]['description']}" for pid in missing]]
    lines += [
        "",
        "Réponds avec un fichier Gherkin (même ligne Feature) qui contient UNIQUEMENT les scénarios corrigés "
        "et les scénarios ajoutés pour les points manquants, avec leurs étiquettes. Ne répète pas les autres.",
    ]
    return "\n".join(lines)


@observe(name="agent de test", as_type="agent", capture_input=False, capture_output=False)
def write_tests(
    settings: Settings,
    index: qa_rag.RagIndex,
    requirement: dict,
    language: str,
    instructions: str = "",
) -> dict:
    """Cas de test d'une exigence : recherche, points à couvrir, rédaction, contrôle de couverture."""
    usage: dict = {}
    stream = live.text_stream()
    live.emit("scope_start", title=f"{requirement['id']} · {requirement['title']}")
    tracing.annotate(input={"exigence": requirement["id"], "titre": requirement["title"], "consignes": instructions})
    try:
        live.status("Recherche des passages utiles dans les documents")
        passages, retrieval = qa_rag.retrieve(settings, index, requirement, usage)
        passages_text = qa_rag.render_passages(passages) or "(aucun passage retrouvé)"
        refs = {p.ref for p in passages}
        live.status(f"{len(passages)} passage(s) retenu(s) (recherche {retrieval['mode']}, {len(retrieval['queries'])} requêtes)")

        points, hypotheses = _coverage_points(settings, requirement, passages_text, language, instructions, usage)
        point_ids = {p["id"] for p in points}
        for point in points:
            point["passages"] = [ref for ref in point["passages"] if ref in refs]
        live.status(f"{len(points)} point(s) à couvrir")

        agent = Agent(
            model=agent_mod.build_model(settings, "rédaction des cas de test"),
            system_prompt=prompts.render(prompts.QA_TESTS, language=language),
            callback_handler=stream,
        )
        text, _ = agent_mod.run_with_continuation(agent, _writer_prompt(requirement, points, hypotheses, passages_text, instructions))
        stream.flush()

        feature: ParsedFeature | None = None
        scenarios: list[dict] = []
        parse_error = ""
        try:
            feature = parse_feature(text)
            scenarios = scenarios_from(feature, requirement["id"], point_ids, refs)
        except GherkinError as exc:
            parse_error = str(exc)
        # Contrôle : Gherkin valide, scénarios complets, chaque point couvert. Une seule reprise.
        invalid = [s for s in scenarios if s["problems"]]
        missing = coverage_of(points, scenarios)["missing"]
        corrections = 0
        if parse_error or invalid or missing:
            corrections = 1
            live.status(
                "Contrôle : "
                + (parse_error and "Gherkin invalide, réécriture" or f"{len(missing)} point(s) non couvert(s), {len(invalid)} scénario(s) à corriger")
            )
            fixed_text, _ = agent_mod.run_with_continuation(agent, _review_prompt(points, missing, invalid, parse_error))
            stream.flush()
            try:
                fixed = parse_feature(fixed_text)
            except GherkinError as exc:
                if feature is None:
                    raise RuntimeError(f"Le modèle n'a pas produit de Gherkin valide pour {requirement['id']} : {exc}") from exc
            else:
                feature = feature or fixed
                kept = [] if parse_error else [s for s in scenarios if not s["problems"]]
                additions = scenarios_from(fixed, requirement["id"], point_ids, refs, start=len(kept))
                names = {s["name"].lower() for s in additions}
                scenarios = [s for s in kept if s["name"].lower() not in names] + additions
        if feature is None or not scenarios:
            raise RuntimeError(f"Aucun cas de test exploitable n'a été produit pour {requirement['id']}.")
        scenarios = [s for s in scenarios if not s["problems"]] or scenarios
        for number, scenario in enumerate(scenarios, 1):
            scenario["id"] = f"{requirement['id']}-T{number:02d}"
        _dedupe_names(scenarios)
        agent_usage, _ = agent_mod.agent_usage(agent)
        add_usage(usage, {k: v for k, v in agent_usage.items() if isinstance(v, (int, float))})
    except Exception as exc:
        stream.flush()
        live.emit("scope_end", ok=False, message=str(exc)[:300])
        raise
    coverage = coverage_of(points, scenarios)
    live.emit("scope_end", ok=True, scenarios=len(scenarios), covered=coverage["covered"], total=coverage["total"])
    result = {
        "requirement_id": requirement["id"],
        "requirement_title": requirement["title"],
        "feature": {"name": feature.name or f"{requirement['id']} - {requirement['title']}", "background": feature.background},
        "coverage_points": points,
        "hypotheses": hypotheses,
        "passages": [p.to_dict() for p in passages],
        "retrieval": retrieval,
        "scenarios": scenarios,
        "coverage": coverage,
        "corrections": corrections,
        "instructions": instructions,
        "model": settings.llm_model_label,
        "usage": usage,
        "generated_at": _now(),
    }
    tracing.annotate(
        output={"scenarios": len(scenarios), **coverage},
        metadata={"mode_recherche": retrieval["mode"], "corrections": str(corrections)},
    )
    return result


def generate_tests(
    settings: Settings,
    storage: Storage,
    campaign_id: str,
    requirement_ids: list[str],
    language: str,
    instructions: str = "",
) -> dict:
    """Étape 2 : écrit les cas de test des exigences choisies, une exigence par fil d'activité."""
    prefix = prefix_of(campaign_id)
    data = storage.get_json(f"{prefix}/requirements.json")
    language = language or data.get("language") or settings.language
    by_id = {requirement["id"]: requirement for requirement in data["requirements"]}
    unknown = [rid for rid in requirement_ids if rid not in by_id or not _REQ_ID.match(rid)]
    if unknown:
        raise KeyError(f"Exigence inconnue : {', '.join(unknown)}")
    index = open_index(settings, storage, campaign_id)
    pinned = prompts.store(settings).resolve_all()
    done: list[dict] = []

    def work(requirement_id: str) -> dict:
        with runctx.bind(campaign_id, "cas de test", prompts=pinned), live.scope(requirement_id):
            result = write_tests(settings, index, by_id[requirement_id], language, instructions)
        key = f"{prefix}/tests/{requirement_id}.json"
        previous = storage.get_json(key) if storage.exists(key) else {}
        result["version"] = int(previous.get("version", 0)) + 1
        storage.put_json(key, result)
        return {"requirement_id": requirement_id, "scenarios": len(result["scenarios"]), **result["coverage"]}

    with ThreadPoolExecutor(max_workers=min(4, len(requirement_ids) or 1)) as pool:
        for item in pool.map(tracing.carry_context(work), requirement_ids):
            done.append(item)
    return {"requirements": done, "scenarios": sum(item["scenarios"] for item in done)}
