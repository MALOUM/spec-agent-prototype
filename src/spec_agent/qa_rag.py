"""Agent QA : recherche de passages dans les documents chargés (RAG).

La spécification et les documents de contexte sont découpés en passages (`qa_docs`), puis
interrogés en quatre temps :

1. **reformulation** : l'exigence est traduite en plusieurs requêtes (règles, limites, erreurs,
   données) par un modèle bon marché, car une seule formulation manque les passages qui
   emploient d'autres mots ;
2. **recherche hybride**, faite par la base (`qa_store`, PostgreSQL et pgvector) : chaque requête
   est cherchée par les mots (plein texte, bon sur les termes exacts, les codes, les noms de
   champs) et par le sens (distance entre vecteurs d'embeddings) ;
3. **fusion** des classements par rang réciproque (RRF), sans avoir à comparer des scores
   d'échelles différentes ;
4. **reclassement** des meilleurs candidats par un modèle, qui juge leur utilité réelle pour
   l'exigence, puis **élargissement** aux passages voisins de la même section.

Avant d'être indexé, chaque passage reçoit une **phrase de contexte** écrite par le modèle, qui a
le document entier sous les yeux (`contextualize`) : « ce délai » ou « le cas précédent »
deviennent trouvables. La phrase compte dans les mots et dans le vecteur du passage, pas dans le
texte montré ensuite au modèle.

Les passages sont rangés dans la table `qa_chunks`, cloisonnés par campagne. Sans modèle
d'embeddings configuré, ou s'il ne répond pas, la recherche reste lexicale et le dit.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

from . import prompts, runctx, tracing
from .config import Settings
from .index import _complete, add_usage, parse_json
from .qa_docs import Chunk, DocSection, document_context
from .qa_store import ChunkStore, StoreError
from .tracing import observe

log = logging.getLogger(__name__)

EMBED_BATCH = 64
RRF_K = 60
PER_QUERY = 12
CANDIDATES = 16
MAX_QUERIES = 4
PASSAGE_PREVIEW_CHARS = 700
# Phrases de contexte : passages confiés à un appel, appels menés de front, longueur gardée.
CONTEXT_BATCH = 8
CONTEXT_WORKERS = 4
CONTEXT_CHARS = 300

_TOKEN = re.compile(r"[a-z0-9_]+")
_STOPWORDS = frozenset(
    """a au aux avec ce ces dans de des du elle en et eux il ils je la le les leur lui ma mais me même mes
    moi mon ne nos notre nous on ou où par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un
    une vos votre vous c d j l à m n s t y est sont être été the of and to in is are for on with as by an
    be or that this it from at not""".split()
)


def tokenize(text: str) -> list[str]:
    norm = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return [token for token in _TOKEN.findall(norm) if token not in _STOPWORDS and len(token) > 1]


# -- fusion des classements ---------------------------------------------------------


def rrf(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Fusion par rang réciproque : un passage bien classé par plusieurs recherches monte."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(fused.items(), key=lambda pair: (-pair[1], pair[0]))


# -- embeddings ---------------------------------------------------------------------


def embed_texts(settings: Settings, texts: list[str]) -> np.ndarray:
    """Vecteurs normalisés des textes, par la passerelle LiteLLM."""
    import litellm

    kwargs: dict = {}
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key
    if settings.llm_api_base:
        kwargs["api_base"] = settings.llm_api_base
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        batch = [text[:8000] for text in texts[start : start + EMBED_BATCH]]
        response = litellm.embedding(model=settings.embedding_model, input=batch, **kwargs)
        data = sorted(response.data, key=lambda item: item["index"])
        vectors += [item["embedding"] for item in data]
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1.0, norms)


# -- index --------------------------------------------------------------------------


@dataclass
class Passage:
    """Un passage retenu pour une exigence, cité `P<n>` dans les prompts et les cas de test."""

    ref: str
    chunk: Chunk
    score: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ref": self.ref,
            "doc_id": self.chunk.doc_id,
            "filename": self.chunk.filename,
            "role": self.chunk.role,
            "section_id": self.chunk.section_id,
            "section_title": self.chunk.section_title,
            "path": self.chunk.path,
            "text": self.chunk.text,
        }


@dataclass
class RagIndex:
    """Passages d'une campagne : leur texte est en mémoire, la recherche se fait dans la base."""

    campaign_id: str
    chunks: list[Chunk]
    store: ChunkStore
    # Renseigné quand tous les passages ont un vecteur de ce modèle : la recherche est alors hybride.
    embedding_model: str = ""
    # Pourquoi la recherche est restée lexicale, quand un modèle d'embeddings était attendu.
    embedding_error: str = ""
    # Jetons dépensés pour préparer l'index (phrases de contexte), à ajouter au compte de la tâche.
    usage: dict = field(default_factory=dict)
    _where: dict[str, int] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._where = {chunk.id: position for position, chunk in enumerate(self.chunks)}

    @property
    def mode(self) -> str:
        return "hybride" if self.embedding_model else "lexicale"

    def has(self, roles: tuple[str, ...]) -> bool:
        return any(chunk.role in roles for chunk in self.chunks)

    def _positions(self, found: list[tuple[str, int]]) -> list[int]:
        return [self._where[key] for doc_id, position in found if (key := f"{doc_id}:{position}") in self._where]

    def search(
        self,
        settings: Settings,
        queries: list[str],
        *,
        limit: int = CANDIDATES,
        roles: tuple[str, ...] = (),
        query_vectors: np.ndarray | None = None,
    ) -> list[tuple[int, float]]:
        """Recherche hybride : un classement par les mots et un par le sens pour chaque requête, fusionnés."""
        queries = [query for query in queries if query.strip()]
        if not queries or not self.chunks:
            return []
        rankings = [
            self._positions(self.store.search_words(self.campaign_id, tokenize(query), PER_QUERY, roles))
            for query in queries
        ]
        if self.embedding_model:
            try:
                vectors = query_vectors if query_vectors is not None else embed_texts(settings, queries)
                for vector in vectors:
                    found = self.store.search_vector(
                        self.campaign_id, self.embedding_model, [float(v) for v in vector], PER_QUERY, roles
                    )
                    rankings.append(self._positions(found))
            except Exception as exc:  # noqa: BLE001 - la recherche lexicale suffit à continuer
                log.warning("Recherche vectorielle indisponible (%s) : classement lexical seul.", type(exc).__name__)
        return rrf(rankings)[:limit]

    def neighbours(self, position: int) -> list[int]:
        """Passages voisins de la même section : le contexte immédiat d'un passage retenu."""
        chunk = self.chunks[position]
        found = []
        for other in (position - 1, position + 1):
            if 0 <= other < len(self.chunks):
                candidate = self.chunks[other]
                if candidate.doc_id == chunk.doc_id and candidate.section_id == chunk.section_id:
                    found.append(other)
        return found


def contextualize(
    settings: Settings, filename: str, sections: list[DocSection], chunks: list[Chunk], language: str
) -> tuple[dict[str, str], dict]:
    """Phrase qui situe chaque passage dans son document. Rend ({clé du passage: phrase}, usage).

    Le document entier précède chaque appel (préfixe commun, mis en cache de prompt) : le premier
    lot part seul pour écrire le cache, les suivants le relisent de front. Un lot dont la réponse
    est inexploitable laisse ses passages sans phrase : ils restent indexés par leurs titres."""
    context = document_context(filename, sections)
    system = prompts.render(prompts.QA_CHUNK_CONTEXT, language=language)
    batches = [chunks[start : start + CONTEXT_BATCH] for start in range(0, len(chunks), CONTEXT_BATCH)]

    def work(batch: list[Chunk]) -> tuple[dict[str, str], dict]:
        user = "Passages à situer :\n\n" + "\n\n".join(
            f'<passage n="{n}" titres="{chunk.path}">\n{chunk.text}\n</passage>' for n, chunk in enumerate(batch)
        )
        try:
            text, counts = _complete(
                settings, settings.llm_model_review, system, user, 1500, "contexte des passages", reasoning="none", context=context
            )
            items = parse_json(text).get("contextes") or []
        except Exception as exc:  # noqa: BLE001 - un passage sans phrase de contexte reste trouvable par ses titres
            log.warning("Phrases de contexte impossibles pour %s (%s).", filename, type(exc).__name__)
            return {}, {}
        found: dict[str, str] = {}
        for item in items if isinstance(items, list) else []:
            try:
                chunk = batch[int(item["n"])]
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            sentence = " ".join(str(item.get("contexte") or "").split())[:CONTEXT_CHARS]
            if sentence:
                found[chunk.key] = sentence
        return found, counts

    contexts: dict[str, str] = {}
    usage: dict = {}
    carried = runctx.carry(work)
    results = [carried(batches[0])] if batches else []
    with ThreadPoolExecutor(max_workers=CONTEXT_WORKERS) as pool:
        results += list(pool.map(carried, batches[1:]))
    for found, counts in results:
        contexts.update(found)
        add_usage(usage, counts)
    return contexts, usage


def search_text(chunk: Chunk) -> str:
    """Mots normalisés d'un passage (sans accents ni mots vides), tels que la base les indexe."""
    return " ".join(tokenize(chunk.searchable))


def build_index(settings: Settings, store: ChunkStore, campaign_id: str, chunks: list[Chunk]) -> RagIndex:
    """Range les passages de la campagne dans la base. Un document inchangé n'est pas réécrit et
    un vecteur déjà calculé (même texte, même modèle) est repris."""
    model = settings.embedding_model
    by_doc: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        by_doc.setdefault(chunk.doc_id, []).append(chunk)
    stored: dict[str, list] = {}
    for item in store.load(campaign_id):
        stored.setdefault(item.chunk.doc_id, []).append(item)

    def unchanged(doc_id: str, items: list[Chunk]) -> bool:
        previous = stored.get(doc_id) or []
        return (
            [item.digest for item in previous] == [chunk.digest for chunk in items]
            and [item.chunk.role for item in previous] == [chunk.role for chunk in items]
            and all((item.embedded and item.embedding_model == model) if model else not item.embedded for item in previous)
        )

    changed = {doc_id: items for doc_id, items in by_doc.items() if not unchanged(doc_id, items)}
    index = RagIndex(campaign_id=campaign_id, chunks=chunks, store=store)
    known: dict[str, Sequence[float]] = {}
    if model and changed:
        try:
            known = dict(store.vectors(campaign_id, model))
            missing = list({chunk.digest: chunk for items in changed.values() for chunk in items if chunk.digest not in known}.values())
            if missing:
                fresh = embed_texts(settings, [chunk.searchable for chunk in missing])
                known.update({chunk.digest: [float(v) for v in fresh[i]] for i, chunk in enumerate(missing)})
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001 - sans embeddings, la recherche reste lexicale
            index.embedding_error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
            log.warning("Embeddings indisponibles (%s) : recherche lexicale seule.", index.embedding_error)
    for doc_id, items in changed.items():
        vectors = [known[chunk.digest] for chunk in items] if model and not index.embedding_error else None
        store.replace_document(campaign_id, doc_id, items, [search_text(chunk) for chunk in items], vectors, model)
    store.keep_documents(campaign_id, list(by_doc))
    if model and chunks and not index.embedding_error:
        index.embedding_model = model
    return index


def load_index(settings: Settings, store: ChunkStore, campaign_id: str) -> RagIndex:
    """Index d'une campagne déjà ingérée (vide si la base n'a aucun passage pour elle)."""
    stored = store.load(campaign_id)
    index = RagIndex(campaign_id=campaign_id, chunks=[item.chunk for item in stored], store=store)
    model = settings.embedding_model
    if model and stored and all(item.embedded and item.embedding_model == model for item in stored):
        index.embedding_model = model
    return index


# -- reformulation et reclassement ----------------------------------------------------


def rewrite_queries(settings: Settings, requirement: dict, usage: dict) -> list[str]:
    """Requêtes de recherche pour une exigence : son énoncé, plus des reformulations du modèle."""
    base = [f"{requirement['title']}. {requirement['statement']}"[:600]]
    try:
        text, counts = _complete(
            settings,
            settings.llm_model_review,
            prompts.render(prompts.QA_QUERIES),
            json.dumps(
                {"titre": requirement["title"], "enonce": requirement["statement"], "criteres": requirement.get("criteria", [])},
                ensure_ascii=False,
            ),
            1000,
            "requêtes de recherche",
            reasoning="none",
        )
        add_usage(usage, counts)
        extra = [str(q).strip()[:300] for q in parse_json(text).get("requetes") or [] if str(q).strip()]
    except Exception as exc:  # noqa: BLE001 - l'énoncé seul reste une requête valable
        log.warning("Reformulation des requêtes impossible (%s).", type(exc).__name__)
        extra = []
    seen: list[str] = []
    for query in base + extra:
        if query not in seen:
            seen.append(query)
    return seen[: MAX_QUERIES + 1]


def rerank(settings: Settings, requirement: dict, index: RagIndex, candidates: list[int], keep: int, usage: dict) -> list[int]:
    """Le modèle note l'utilité de chaque candidat pour tester l'exigence ; on garde les meilleurs."""
    if len(candidates) <= 2:
        return candidates
    blocks = [
        f'<passage n="{n}" document="{index.chunks[position].filename}" titres="{index.chunks[position].path}">\n'
        f"{index.chunks[position].text[:PASSAGE_PREVIEW_CHARS]}\n</passage>"
        for n, position in enumerate(candidates)
    ]
    user = f"Exigence : {requirement['title']}\n{requirement['statement']}\n\n" + "\n\n".join(blocks)
    try:
        text, counts = _complete(
            settings,
            settings.llm_model_review,
            prompts.render(prompts.QA_RERANK),
            user,
            1500,
            "reclassement des passages",
            reasoning="none",
        )
        add_usage(usage, counts)
        notes: dict[int, float] = {}
        for item in parse_json(text).get("passages") or []:
            try:
                notes[int(item["n"])] = float(item["note"])
            except (KeyError, TypeError, ValueError):
                continue
    except Exception as exc:  # noqa: BLE001 - à défaut, l'ordre de la fusion est gardé
        log.warning("Reclassement impossible (%s) : ordre de la recherche gardé.", type(exc).__name__)
        return candidates[:keep]
    if not notes:
        return candidates[:keep]
    ranked = sorted(range(len(candidates)), key=lambda n: (-notes.get(n, 0.0), n))
    useful = [candidates[n] for n in ranked if notes.get(n, 0.0) >= 2]
    # Jamais vide : si le modèle ne juge rien utile, les deux mieux notés restent sous ses yeux.
    return (useful or [candidates[n] for n in ranked[:2]])[:keep]


@observe(name="recherche de passages", as_type="retriever", capture_input=False, capture_output=False)
def retrieve(
    settings: Settings,
    index: RagIndex,
    requirement: dict,
    usage: dict,
    *,
    keep: int = 8,
    roles: tuple[str, ...] = (),
    advanced: bool = True,
) -> tuple[list[Passage], dict]:
    """Passages utiles à une exigence, avec le détail de la recherche (requêtes, mode, effectifs).

    `advanced=False` saute la reformulation et le reclassement (affinage par lots, où chaque
    exigence ne justifie pas deux appels au modèle).
    """
    queries = rewrite_queries(settings, requirement, usage) if advanced else [
        f"{requirement['title']}. {requirement['statement']}"[:600]
    ]
    fused = index.search(settings, queries, roles=roles)
    candidates = [position for position, _ in fused]
    # La section d'où vient l'exigence compte toujours parmi les candidats (document parent).
    source = requirement.get("source") or {}
    if not roles or "spec" in roles:
        for position, chunk in enumerate(index.chunks):
            if (
                chunk.doc_id == source.get("doc_id")
                and chunk.section_id == source.get("section_id")
                and position not in candidates
                and len(candidates) < CANDIDATES + 6
            ):
                candidates.append(position)
    kept = rerank(settings, requirement, index, candidates, keep, usage) if advanced else candidates[:keep]
    # Élargissement : un voisin immédiat de chacun des trois meilleurs, s'il reste de la place.
    expanded = list(kept)
    for position in kept[:3]:
        for other in index.neighbours(position):
            if other not in expanded and len(expanded) < keep + 3 and (not roles or index.chunks[other].role in roles):
                expanded.append(other)
    scores = dict(fused)
    passages = [
        Passage(ref=f"P{n}", chunk=index.chunks[position], score=round(scores.get(position, 0.0), 5))
        for n, position in enumerate(expanded, 1)
    ]
    details = {
        "mode": index.mode,
        "queries": queries,
        "candidates": len(candidates),
        "kept": len(passages),
        "reranked": advanced,
    }
    tracing.annotate(
        input={"exigence": requirement.get("id"), "requetes": queries},
        output=[{"ref": p.ref, "document": p.chunk.filename, "titres": p.chunk.path} for p in passages],
        metadata={"mode": index.mode, "candidats": str(len(candidates))},
    )
    return passages, details


def render_passages(passages: list[Passage]) -> str:
    return "\n\n".join(
        f'<passage ref="{p.ref}" document="{p.chunk.filename}" role="{p.chunk.role}" titres="{p.chunk.path}">\n'
        f"{p.chunk.text}\n</passage>"
        for p in passages
    )
