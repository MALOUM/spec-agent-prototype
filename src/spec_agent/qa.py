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
from . import failures, live, prompts, qa_rag, runctx, tracing
from .config import Settings
from .index import _complete, add_usage, parse_json
from .qa_docs import Chunk, DocSection, DocumentError, chunk_document, split_sections, to_markdown
from .qa_gherkin import GherkinError, ParsedFeature, parse_feature
from .storage import Storage
from .tracing import observe

# Texte confié à un appel d'extraction (caractères). Une section dense donne une exigence toutes
# les 150 à 200 lettres : au-delà de 6 000, la réponse JSON dépasse la limite de sortie et arrive
# coupée. Les sections plus longues sont découpées aux paragraphes.
EXTRACT_GROUP_CHARS = 6_000
# En dessous, un texte dont la réponse est encore coupée n'est plus redécoupé.
EXTRACT_MIN_CHARS = 1_200
EXTRACT_WORKERS = 4
REFINE_BATCH = 5
REFINE_WORKERS = 4
MAX_REQUIREMENTS = 400
MAX_COVERAGE_POINTS = 24

TYPES = ("fonctionnelle", "regle_metier", "interface", "donnees", "securite", "performance", "contrainte")
PRIORITIES = ("haute", "moyenne", "basse")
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
            if isinstance(exc, DocumentError):
                body.update(message=str(exc), hint="", detail="")
            live.remember_failure(campaign_id, body, scope)
            key = f"{prefix_of(campaign_id)}/errors/{scope}.json" if scope else f"{prefix_of(campaign_id)}/error.json"
            from .config import load_settings

            Storage(load_settings()).put_json(key, body)
        except Exception:  # noqa: BLE001, S110 - l'erreur d'origine doit rester celle de la tâche
            pass
        raise


# -- documents et index ---------------------------------------------------------------


def ingest_documents(settings: Settings, storage: Storage, campaign_id: str, documents: list[dict]) -> qa_rag.RagIndex:
    """Lit chaque document, le découpe, puis (re)construit l'index de recherche de la campagne.

    `documents` : [{"id", "key", "filename", "role"}] avec `role` = "spec" ou "context".
    """
    prefix = prefix_of(campaign_id)
    chunks: list[Chunk] = []
    for document in documents:
        doc_prefix = f"{prefix}/documents/{document['id']}"
        sections_key = f"{doc_prefix}/sections.json"
        if storage.exists(sections_key):
            sections = [DocSection(**item) for item in storage.get_json(sections_key)["sections"]]
        else:
            live.status(f"Lecture de « {document['filename']} »")
            markdown = to_markdown(document["filename"], storage.get_bytes(document["key"]))
            sections = split_sections(markdown)
            if not sections:
                raise DocumentError(f"Le document « {document['filename']} » ne contient aucun texte exploitable.")
            storage.put_text(f"{doc_prefix}/text.md", markdown)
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
        chunks += chunk_document(document["id"], document["filename"], document["role"], sections)
    live.status(f"Index de recherche : {len(chunks)} passages dans {len(documents)} document(s)")
    index = qa_rag.build_index(settings, storage, prefix, chunks)
    if index.embedding_error:
        live.status("Embeddings indisponibles : la recherche se fera sur les mots seulement.", level="warn")
    return index


def _sections_of(storage: Storage, campaign_id: str, document: dict) -> list[DocSection]:
    data = storage.get_json(f"{prefix_of(campaign_id)}/documents/{document['id']}/sections.json")
    return [DocSection(**item) for item in data["sections"]]


# -- étape 1 : exigences -----------------------------------------------------------------


class ModelOutputError(RuntimeError):
    """Réponse du modèle inexploitable après découpage : rejouer la tâche donnerait le même résultat."""


def split_text(text: str, limit: int) -> list[str]:
    """Coupe un texte en morceaux d'au plus `limit` caractères, aux paragraphes puis aux lignes."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    for block in re.split(r"(?<=\n)\s*\n", text):
        pieces = [block]
        if len(block) > limit:  # paragraphe géant (tableau, liste) : coupé aux lignes, puis au plus court
            pieces = []
            for line in block.splitlines(keepends=True):
                pieces += [line[i : i + limit] for i in range(0, len(line), limit)]
        for piece in pieces:
            if current and len(current) + len(piece) > limit:
                parts.append(current)
                current = ""
            current += piece
    if current.strip():
        parts.append(current)
    return parts


def group_sections(sections: list[DocSection], limit: int = EXTRACT_GROUP_CHARS) -> list[list[DocSection]]:
    """Regroupe les petites sections et découpe les longues : chaque groupe tient dans un appel.

    Les morceaux d'une section longue gardent son identifiant et son titre.
    """
    groups: list[list[DocSection]] = []
    size = 0
    for section in sections:
        for text in split_text(section.text, limit):
            part = DocSection(id=section.id, index=section.index, title=section.title, text=text)
            if groups and size + len(text) <= limit:
                groups[-1].append(part)
                size += len(text)
            else:
                groups.append([part])
                size = len(text)
    return groups


def _halves(group: list[DocSection]) -> list[list[DocSection]]:
    """Deux moitiés d'un groupe dont la réponse a été coupée ; vide s'il est déjà trop petit."""
    if len(group) > 1:
        middle = len(group) // 2
        return [group[:middle], group[middle:]]
    section = group[0]
    if len(section.text) <= EXTRACT_MIN_CHARS:
        return []
    parts = split_text(section.text, max(len(section.text) // 2 + 200, EXTRACT_MIN_CHARS))
    if len(parts) < 2:
        return []
    return [[DocSection(id=section.id, index=section.index, title=section.title, text=text)] for text in parts]


def _clean(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _normalize_requirement(item: dict, document: dict, sections: dict[str, DocSection], fallback: DocSection) -> dict | None:
    title, statement = _clean(item.get("titre"), 160), _clean(item.get("enonce"), 1200)
    if not statement:
        return None
    section = sections.get(str(item.get("section") or "").strip(), fallback)
    quote = _clean(item.get("extrait"), 400)
    kind = str(item.get("type") or "").strip().lower()
    priority = str(item.get("priorite") or "").strip().lower()
    criteria = [_clean(c, 400) for c in item.get("criteres") or [] if _clean(c, 400)] if isinstance(item.get("criteres"), list) else []
    return {
        "title": title or statement[:80],
        "statement": statement,
        "type": kind if kind in TYPES else "fonctionnelle",
        "priority": priority if priority in PRIORITIES else "moyenne",
        "criteria": criteria[:12],
        "testable": item.get("testable") is not False,
        "note": _clean(item.get("note"), 400),
        "source": {
            "doc_id": document["id"],
            "filename": document["filename"],
            "section_id": section.id,
            "section_title": section.title,
            "quote": quote,
            # L'extrait est-il bien dans la section ? Sinon l'écran le signale au relecteur.
            "quote_found": bool(quote) and _squash(quote) in _squash(section.text),
        },
    }


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def _extract_group(
    settings: Settings,
    document: dict,
    outline: list[str],
    group: list[DocSection],
    language: str,
    sections: dict[str, DocSection] | None = None,
) -> tuple[list[dict], dict]:
    """Exigences d'un groupe de sections. Une réponse coupée par la limite de sortie fait redécouper
    le groupe en deux plutôt que redemander la même chose ; `sections` porte les sections entières,
    pour retrouver les extraits cités."""
    body = "\n\n".join(f'<section id="{s.id}" titre="{s.title}">\n{s.text}\n</section>' for s in group)
    user = (
        f"Document : {document['filename']}\nPlan du document :\n"
        + "\n".join(f"- {title}" for title in outline)
        + f"\n\nSections à analyser :\n\n{body}"
    )
    by_id = {section.id: section for section in group} | (sections or {})
    limit = max(settings.llm_max_tokens, 8000)
    last_error: Exception | None = None
    usage: dict = {}
    for _ in range(2):  # une réponse illisible (hors coupure) est redemandée une fois
        text, counts = _complete(
            settings, settings.llm_model, prompts.render(prompts.QA_EXTRACT, language=language), user, limit, "extraction des exigences"
        )
        add_usage(usage, counts)
        truncated = counts.get("outputTokens", 0) >= limit
        try:
            items = parse_json(text).get("exigences") or []
        except (ValueError, AttributeError) as exc:
            last_error = exc
            if truncated:
                break
            continue
        found = [
            normalized
            for item in items
            if isinstance(item, dict) and (normalized := _normalize_requirement(item, document, by_id, by_id[group[0].id]))
        ]
        return found, usage
    halves = _halves(group) if counts.get("outputTokens", 0) >= limit else []
    if halves:
        live.status(f"{group[0].title[:80]} : réponse trop longue, texte redécoupé en {len(halves)}", level="warn")
        found = []
        for half in halves:
            items, more = _extract_group(settings, document, outline, half, language, sections)
            found += items
            add_usage(usage, more)
        return found, usage
    raise ModelOutputError(f"Le modèle n'a pas renvoyé d'exigences lisibles pour « {group[0].title} » ({last_error}).")


def number_requirements(found: list[dict]) -> list[dict]:
    """Retire les doublons (même énoncé) et numérote EX-001, EX-002… dans l'ordre du document."""
    seen: set[str] = set()
    numbered = []
    for item in found:
        key = _squash(item["statement"])
        if key in seen:
            continue
        seen.add(key)
        numbered.append({"id": f"EX-{len(numbered) + 1:03d}", **item, "refined": False})
        if len(numbered) >= MAX_REQUIREMENTS:
            break
    return numbered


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
    with runctx.bind(campaign_id, "exigences", prompts=prompts.store(settings).resolve_all()):
        live.emit("scope_start", title="Extraction des exigences")
        if attempt:
            live.status(f"Nouvelle tentative ({attempt + 1}) après une erreur : les parties déjà lues sont gardées.", level="warn")
        try:
            ingest_documents(settings, storage, campaign_id, documents)
            for document in specs:
                sections = _sections_of(storage, campaign_id, document)
                groups = group_sections(sections)
                outline = [section.title for section in sections]
                live.status(f"« {document['filename']} » : {len(sections)} sections à lire")

                whole = {section.id: section for section in sections}

                def work(
                    group: list[DocSection],
                    document: dict = document,
                    outline: list[str] = outline,
                    whole: dict[str, DocSection] = whole,
                ) -> tuple[list[dict], dict]:
                    titles = ", ".join(dict.fromkeys(section.title for section in group))[:120]
                    # Un groupe déjà lu (tentative précédente de la tâche) n'est pas redemandé au modèle.
                    digest = hashlib.sha256("\x00".join([language, *(s.id + s.text for s in group)]).encode()).hexdigest()[:20]
                    key = f"{prefix}/extract/{document['id']}-{digest}.json"
                    saved = storage.get_json(key) if storage.exists(key) else None
                    if isinstance(saved, dict) and isinstance(saved.get("items"), list):
                        live.status(f"{titles} : {len(saved['items'])} exigence(s), déjà lues")
                        return saved["items"], {}
                    items, counts = _extract_group(settings, document, outline, group, language, whole)
                    storage.put_json(key, {"items": items})
                    live.status(f"{titles} : {len(items)} exigence(s)")
                    return items, counts

                with ThreadPoolExecutor(max_workers=EXTRACT_WORKERS) as pool:
                    for items, counts in pool.map(runctx.carry(work), groups):
                        found += items
                        add_usage(usage, counts)
            requirements = number_requirements(found)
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
        "requirements": requirements,
    }
    storage.put_json(f"{prefix}/requirements.json", data)
    summary = summarize_requirements(requirements)
    tracing.annotate(output=summary, metadata={k: str(v) for k, v in usage.items()})
    return summary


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
            index = ingest_documents(settings, storage, campaign_id, documents)
            if not index.positions(roles=("context",)):
                raise DocumentError("Aucun document de contexte à exploiter : chargez-en un d'abord.")
            batches = [requirements[i : i + REFINE_BATCH] for i in range(0, len(requirements), REFINE_BATCH)]
            usage: dict = dict(data.get("usage") or {})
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
    index = qa_rag.load_index(storage, prefix)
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
