"""Agent QA : extraction des exigences d'une spécification, selon sa taille.

- **Un seul passage** : sous le seuil `QA_SINGLE_PASS_MAX_CHARS`, le document entier est confié au
  modèle en un appel. Il voit toutes les sections à la fois et ne relève chaque règle qu'une fois.
- **Par parties, puis consolidation** : au-dessus, le document est lu par groupes de sections en
  parallèle. Chaque appel reçoit le **document entier** (préfixe commun, mis en cache de prompt :
  les appels suivants le relisent à tarif réduit) puis la portion à analyser : le modèle garde les
  définitions, les renvois et les exceptions sous les yeux, et seule la réponse est découpée. Si
  le document dépasse `QA_CONTEXT_MAX_CHARS`, chaque partie ne reçoit que le plan du document.
  Une partie qui ne donne aucune exigence est relue une fois (contrôle de complétude). Une règle
  répétée dans deux chapitres sort deux fois : les exigences relevées sont ensuite **consolidées**. Le programme regroupe celles qui se
  ressemblent, le modèle dit lesquelles énoncent la même règle, et le programme applique ses
  fusions après contrôle : une fusion ne peut ni inventer ni perdre une exigence, et l'exigence
  gardée conserve toutes les sources.

Replis : une réponse coupée en un seul passage fait basculer sur la lecture par groupes ; une
consolidation en échec laisse le dédoublonnage simple (énoncés identiques).
"""

from __future__ import annotations

import logging
import re

from . import live, prompts, qa_rag
from .config import Settings
from .index import _complete, add_usage, parse_json
from .qa_docs import DocSection

log = logging.getLogger(__name__)

# Texte confié à un appel d'extraction par groupes (caractères). Une section dense donne une
# exigence toutes les 150 à 200 lettres : au-delà de 6 000, la réponse JSON dépasse la limite de
# sortie et arrive coupée. Les sections plus longues sont découpées aux paragraphes.
EXTRACT_GROUP_CHARS = 6_000
# En dessous, un texte dont la réponse est encore coupée n'est plus redécoupé.
EXTRACT_MIN_CHARS = 1_200
MAX_REQUIREMENTS = 400

SINGLE_PASS = "single_pass"
# Lecture par parties, chacune avec le document entier sous les yeux du modèle.
IN_CONTEXT = "in_context"
# Lecture par parties avec le seul plan du document (document trop long pour le contexte du modèle).
MAP_REDUCE = "map_reduce"
# Une partie d'au moins cette taille qui ne donne aucune exigence est relue une fois.
RECHECK_MIN_CHARS = 600
RECHECK_NOTE = (
    "Contrôle : un premier passage n'a relevé aucune exigence dans cette portion. Relis-la attentivement. "
    "Si elle n'en énonce vraiment aucune (historique, présentation, sommaire), réponds par une liste vide."
)

# Consolidation : deux exigences sont candidates à la fusion si leurs énoncés partagent cette part
# de leurs mots (indice de Jaccard), ou si leurs vecteurs sont à cette proximité (cosinus).
SIMILAR_WORDS = 0.5
SIMILAR_VECTORS = 0.86
MAX_CLUSTER = 8
CONSOLIDATE_BATCH = 40

TYPES = ("fonctionnelle", "regle_metier", "interface", "donnees", "securite", "performance", "contrainte")
PRIORITIES = ("haute", "moyenne", "basse")


class TruncatedAnswer(RuntimeError):
    """Réponse du modèle coupée par la limite de sortie."""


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
    split: bool = True,
    context: str = "",
    note: str = "",
) -> tuple[list[dict], dict]:
    """Exigences d'un groupe de sections. Une réponse coupée par la limite de sortie fait redécouper
    le groupe en deux plutôt que redemander la même chose ; `sections` porte les sections entières,
    pour retrouver les extraits cités. Avec `split=False` (document lu en un seul passage), une
    réponse coupée lève `TruncatedAnswer` : l'appelant bascule sur la lecture par groupes."""
    body = "\n\n".join(f'<section id="{s.id}" titre="{s.title}">\n{s.text}\n</section>' for s in group)
    if context:
        # Le document entier précède (préfixe commun à tous les appels, mis en cache) : seule la
        # portion change d'un appel à l'autre.
        prompt = prompts.QA_EXTRACT_CONTEXT
        user = f"PORTION à analyser dans cet appel :\n\n{body}"
    else:
        prompt = prompts.QA_EXTRACT
        user = (
            f"Document : {document['filename']}\nPlan du document :\n"
            + "\n".join(f"- {title}" for title in outline)
            + f"\n\nSections à analyser :\n\n{body}"
        )
    if note:
        user += f"\n\n{note}"
    by_id = {section.id: section for section in group} | (sections or {})
    limit = max(settings.llm_max_tokens, 8000)
    last_error: Exception | None = None
    usage: dict = {}
    for _ in range(2):  # une réponse illisible (hors coupure) est redemandée une fois
        text, counts = _complete(
            settings, settings.llm_model, prompts.render(prompt, language=language), user, limit, "extraction des exigences",
            **({"context": context} if context else {}),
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
    truncated = counts.get("outputTokens", 0) >= limit
    if truncated and not split:
        raise TruncatedAnswer(f"Réponse coupée à {limit} tokens pour « {document['filename']} ».")
    halves = _halves(group) if truncated else []
    if halves:
        live.status(f"{group[0].title[:80]} : réponse trop longue, texte redécoupé en {len(halves)}", level="warn")
        found = []
        for half in halves:
            items, more = _extract_group(settings, document, outline, half, language, sections, context=context, note=note)
            found += items
            add_usage(usage, more)
        return found, usage
    raise ModelOutputError(f"Le modèle n'a pas renvoyé d'exigences lisibles pour « {group[0].title} » ({last_error}).")


def dedupe(found: list[dict]) -> list[dict]:
    """Réunit les exigences au même énoncé (à la casse et à la ponctuation près), sources comprises."""
    first: dict[str, int] = {}
    groups: dict[int, list[int]] = {}
    for n, item in enumerate(found):
        key = _squash(item["statement"])
        if key in first:
            groups.setdefault(first[key], [first[key]]).append(n)
        else:
            first[key] = n
    return merge_requirements(found, [(keep, members) for keep, members in groups.items()])


def number_requirements(found: list[dict], *, deduplicate: bool = True) -> list[dict]:
    """Retire les doublons (même énoncé) et numérote EX-001, EX-002… dans l'ordre du document."""
    items = dedupe(found) if deduplicate else found
    return [{"id": f"EX-{n:03d}", **item, "refined": False} for n, item in enumerate(items[:MAX_REQUIREMENTS], 1)]


# -- choix du mode ---------------------------------------------------------------------


def choose_mode(chars: int, threshold: int, context_limit: int = 0) -> str:
    """Un seul passage jusqu'au seuil inclus. Au-delà, lecture par parties puis consolidation :
    avec le document entier joint à chaque partie tant qu'il tient sous `context_limit`, avec son
    plan seul ensuite."""
    if chars <= threshold:
        return SINGLE_PASS
    return IN_CONTEXT if chars <= context_limit else MAP_REDUCE


def document_context(document: dict, sections: list[DocSection]) -> str:
    """Le document entier, tel qu'il est joint à chaque appel : identique d'un appel à l'autre,
    pour être lu depuis le cache de prompt."""
    body = "\n\n".join(f"## {section.title}\n\n{section.text}" for section in sections)
    return f"DOCUMENT ENTIER : {document['filename']}\n\n<document>\n{body}\n</document>"


def extract_single_pass(
    settings: Settings, document: dict, sections: list[DocSection], language: str
) -> tuple[list[dict], dict]:
    """Toutes les exigences du document en un appel. Lève `TruncatedAnswer` si la réponse est coupée."""
    outline = [section.title for section in sections]
    return _extract_group(
        settings, document, outline, sections, language, {section.id: section for section in sections}, split=False
    )


# -- consolidation (reduce) --------------------------------------------------------------


def _words(text: str) -> frozenset[str]:
    return frozenset(qa_rag.tokenize(text))


def similar_pairs(settings: Settings, statements: list[str]) -> list[tuple[int, int, float]]:
    """Paires d'énoncés proches, par les mots et, si un modèle d'embeddings répond, par le sens."""
    pairs: dict[tuple[int, int], float] = {}
    words = [_words(statement) for statement in statements]
    for i in range(len(statements)):
        for j in range(i + 1, len(statements)):
            union = len(words[i] | words[j])
            score = len(words[i] & words[j]) / union if union else 0.0
            if score >= SIMILAR_WORDS:
                pairs[(i, j)] = score
    if settings.embedding_model and len(statements) > 1:
        try:
            vectors = qa_rag.embed_texts(settings, statements)
            scores = vectors @ vectors.T
            for i in range(len(statements)):
                for j in range(i + 1, len(statements)):
                    if float(scores[i, j]) >= SIMILAR_VECTORS:
                        pairs[(i, j)] = max(pairs.get((i, j), 0.0), float(scores[i, j]))
        except Exception as exc:  # noqa: BLE001 - la ressemblance par les mots suffit à continuer
            log.warning("Embeddings indisponibles pour la consolidation (%s) : ressemblance par les mots.", type(exc).__name__)
    return [(i, j, score) for (i, j), score in pairs.items()]


def cluster(count: int, pairs: list[tuple[int, int, float]], limit: int = MAX_CLUSTER) -> list[list[int]]:
    """Groupes d'exigences à comparer : les paires les plus proches d'abord, groupes bornés à `limit`."""
    parent = list(range(count))
    size = [1] * count

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j, _ in sorted(pairs, key=lambda pair: (-pair[2], pair[0], pair[1])):
        a, b = root(i), root(j)
        if a != b and size[a] + size[b] <= limit:
            parent[b] = a
            size[a] += size[b]
    groups: dict[int, list[int]] = {}
    for i in range(count):
        groups.setdefault(root(i), []).append(i)
    return [members for members in groups.values() if len(members) > 1]


def _render_candidates(found: list[dict], numbers: list[int]) -> str:
    blocks = []
    for n in numbers:
        item = found[n]
        blocks.append(
            f'<exigence n="{n}" section="{item["source"]["section_title"]}">\n'
            f"Titre : {item['title']}\nÉnoncé : {item['statement']}\n</exigence>"
        )
    return "\n\n".join(blocks)


def check_merges(answer: object, allowed: set[int]) -> list[tuple[int, list[int]]]:
    """Fusions valides d'une réponse : numéros connus du lot, chacun utilisé une seule fois,
    l'exigence gardée faisant partie de celles qu'elle remplace. Le reste est ignoré."""
    merges: list[tuple[int, list[int]]] = []
    used: set[int] = set()
    items = answer.get("fusions") if isinstance(answer, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("fusionner"), list):
            continue
        try:
            keep = int(item.get("garder"))
            members = list(dict.fromkeys(int(n) for n in item["fusionner"]))
        except (TypeError, ValueError):
            continue
        if keep not in members:
            members.insert(0, keep)
        if len(members) < 2 or any(n not in allowed or n in used for n in members):
            continue
        used.update(members)
        merges.append((keep, members))
    return merges


def merge_requirements(found: list[dict], merges: list[tuple[int, list[int]]]) -> list[dict]:
    """Applique les fusions : l'exigence gardée prend la place de la première du groupe dans le
    document, garde son énoncé et réunit les sources et les critères de toutes."""
    replaced: dict[int, dict | None] = {}
    for keep, members in merges:
        members = sorted(members)
        kept = found[keep]
        sources, criteria = [], []
        for n in [keep, *[m for m in members if m != keep]]:
            for source in found[n].get("sources") or [found[n]["source"]]:
                if source not in sources:
                    sources.append(source)
            for criterion in found[n].get("criteria") or []:
                if criterion not in criteria:
                    criteria.append(criterion)
        priority = min((found[n]["priority"] for n in members), key=PRIORITIES.index)
        merged = {
            **kept,
            "criteria": criteria[:12],
            "priority": priority,
            "testable": any(found[n].get("testable", True) for n in members),
            "sources": sources,
            "merged_from": sum(int(found[n].get("merged_from") or 1) for n in members),
        }
        for n in members:
            replaced[n] = None
        replaced[members[0]] = merged
    return [replaced.get(n, item) for n, item in enumerate(found) if replaced.get(n, item) is not None]


def consolidate(settings: Settings, found: list[dict], language: str) -> tuple[list[dict], dict, dict]:
    """Reduce : fusionne les exigences qui énoncent la même règle. Rend (exigences, détail, usage).

    Seules les exigences qui se ressemblent partent au modèle, par lots : le coût suit le nombre de
    doublons probables, pas la taille du document."""
    usage: dict = {}
    groups = cluster(len(found), similar_pairs(settings, [item["statement"] for item in found]))
    details = {"candidates": len(found), "compared": sum(len(group) for group in groups), "merged": 0}
    if not groups:
        return found, details, usage
    batches: list[list[list[int]]] = [[]]
    for group in sorted(groups, key=lambda members: members[0]):
        if batches[-1] and sum(len(g) for g in batches[-1]) + len(group) > CONSOLIDATE_BATCH:
            batches.append([])
        batches[-1].append(group)
    merges: list[tuple[int, list[int]]] = []
    for batch in batches:
        numbers = [n for group in batch for n in group]
        user = (
            "Exigences à comparer, par groupes d'énoncés proches :\n\n"
            + "\n\n".join(f"<groupe>\n{_render_candidates(found, group)}\n</groupe>" for group in batch)
        )
        text, counts = _complete(
            settings,
            settings.llm_model,
            prompts.render(prompts.QA_CONSOLIDATE, language=language),
            user,
            4000,
            "consolidation des exigences",
        )
        add_usage(usage, counts)
        merges += check_merges(parse_json(text), set(numbers))
    result = merge_requirements(found, merges)
    details["merged"] = len(found) - len(result)
    return result, details, usage
