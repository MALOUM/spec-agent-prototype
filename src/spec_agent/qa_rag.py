"""Agent QA : recherche de passages dans les documents chargés (RAG).

La spécification et les documents de contexte sont découpés en passages (`qa_docs`), puis
interrogés en quatre temps :

1. **reformulation** : l'exigence est traduite en plusieurs requêtes (règles, limites, erreurs,
   données) par un modèle bon marché, car une seule formulation manque les passages qui
   emploient d'autres mots ;
2. **recherche hybride** : chaque requête interroge un index lexical (BM25, bon sur les termes
   exacts, les codes, les noms de champs) et un index vectoriel (embeddings, bon sur le sens) ;
3. **fusion** des classements par rang réciproque (RRF), sans avoir à comparer des scores
   d'échelles différentes ;
4. **reclassement** des meilleurs candidats par un modèle, qui juge leur utilité réelle pour
   l'exigence, puis **élargissement** aux passages voisins de la même section.

L'index tient en mémoire (quelques milliers de passages au plus par campagne) et se range sur
S3 avec la campagne : pas de base vectorielle à exploiter. Sans modèle d'embeddings configuré,
ou s'il ne répond pas, la recherche reste lexicale et le dit.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from . import prompts, tracing
from .config import Settings
from .index import _complete, add_usage, parse_json
from .qa_docs import Chunk
from .storage import Storage
from .tracing import observe

log = logging.getLogger(__name__)

EMBED_BATCH = 64
RRF_K = 60
PER_QUERY = 12
CANDIDATES = 16
MAX_QUERIES = 4
PASSAGE_PREVIEW_CHARS = 700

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


# -- index lexical ------------------------------------------------------------------


class BM25:
    """BM25 Okapi sur les passages (k1 = 1,5 ; b = 0,75)."""

    def __init__(self, documents: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self._k1, self._b = k1, b
        self._lengths = [len(tokens) for tokens in documents]
        self._average = (sum(self._lengths) / len(documents)) if documents else 0.0
        self._frequencies = [Counter(tokens) for tokens in documents]
        document_frequency: Counter[str] = Counter()
        for frequencies in self._frequencies:
            document_frequency.update(frequencies.keys())
        total = len(documents)
        self._idf = {
            term: math.log(1 + (total - count + 0.5) / (count + 0.5)) for term, count in document_frequency.items()
        }

    def scores(self, query: list[str]) -> list[float]:
        scores = [0.0] * len(self._frequencies)
        for term in set(query):
            idf = self._idf.get(term)
            if idf is None:
                continue
            for position, frequencies in enumerate(self._frequencies):
                count = frequencies.get(term)
                if count:
                    norm = 1 - self._b + self._b * self._lengths[position] / (self._average or 1.0)
                    scores[position] += idf * count * (self._k1 + 1) / (count + self._k1 * norm)
        return scores


def _top(scores: list[float], limit: int, allowed: set[int] | None = None) -> list[int]:
    ranked = sorted(
        (i for i, score in enumerate(scores) if score > 0 and (allowed is None or i in allowed)),
        key=lambda i: scores[i],
        reverse=True,
    )
    return ranked[:limit]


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
    chunks: list[Chunk]
    embeddings: np.ndarray | None = None
    embedding_model: str = ""
    # Pourquoi la recherche est restée lexicale, quand un modèle d'embeddings était attendu.
    embedding_error: str = ""
    _bm25: BM25 | None = field(default=None, repr=False)

    @property
    def mode(self) -> str:
        return "hybride" if self.embeddings is not None else "lexicale"

    def _lexical(self) -> BM25:
        if self._bm25 is None:
            self._bm25 = BM25([tokenize(chunk.searchable) for chunk in self.chunks])
        return self._bm25

    def positions(self, *, roles: tuple[str, ...] = (), doc_ids: tuple[str, ...] = ()) -> set[int] | None:
        if not roles and not doc_ids:
            return None
        return {
            i
            for i, chunk in enumerate(self.chunks)
            if (not roles or chunk.role in roles) and (not doc_ids or chunk.doc_id in doc_ids)
        }

    def search(
        self,
        settings: Settings,
        queries: list[str],
        *,
        limit: int = CANDIDATES,
        allowed: set[int] | None = None,
        query_vectors: np.ndarray | None = None,
    ) -> list[tuple[int, float]]:
        """Recherche hybride : un classement lexical et un classement vectoriel par requête, fusionnés."""
        queries = [query for query in queries if query.strip()]
        if not queries or not self.chunks:
            return []
        rankings = [_top(self._lexical().scores(tokenize(query)), PER_QUERY, allowed) for query in queries]
        if self.embeddings is not None:
            try:
                vectors = query_vectors if query_vectors is not None else embed_texts(settings, queries)
                similarities = vectors @ self.embeddings.T
                for row in similarities:
                    rankings.append(_top([float(value) for value in row], PER_QUERY, allowed))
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


def index_keys(prefix: str) -> tuple[str, str]:
    return f"{prefix}/index/chunks.json", f"{prefix}/index/embeddings.npy"


def build_index(settings: Settings, storage: Storage, prefix: str, chunks: list[Chunk]) -> RagIndex:
    """Construit l'index de la campagne et le range sur S3. Les vecteurs déjà calculés sont repris."""
    chunks_key, vectors_key = index_keys(prefix)
    index = RagIndex(chunks=chunks)
    if settings.embedding_model and chunks:
        known: dict[str, np.ndarray] = {}
        try:
            if storage.exists(chunks_key) and storage.exists(vectors_key):
                previous = storage.get_json(chunks_key)
                if previous.get("embedding_model") == settings.embedding_model:
                    matrix = np.load(io.BytesIO(storage.get_bytes(vectors_key)))
                    known = {item["digest"]: matrix[i] for i, item in enumerate(previous["chunks"]) if i < len(matrix)}
        except Exception:  # noqa: BLE001 - un ancien index illisible est simplement recalculé
            known = {}
        try:
            missing = [chunk for chunk in chunks if chunk.digest not in known]
            if missing:
                fresh = embed_texts(settings, [chunk.searchable for chunk in missing])
                known.update({chunk.digest: fresh[i] for i, chunk in enumerate(missing)})
            index.embeddings = np.vstack([known[chunk.digest] for chunk in chunks]).astype(np.float32)
            index.embedding_model = settings.embedding_model
        except Exception as exc:  # noqa: BLE001 - sans embeddings, la recherche reste lexicale
            index.embedding_error = f"{type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
            log.warning("Embeddings indisponibles (%s) : recherche lexicale seule.", index.embedding_error)
    storage.put_json(
        chunks_key,
        {
            "embedding_model": index.embedding_model,
            "embedding_error": index.embedding_error,
            "mode": index.mode,
            "chunks": [chunk.to_dict() for chunk in chunks],
        },
    )
    if index.embeddings is not None:
        buffer = io.BytesIO()
        np.save(buffer, index.embeddings)
        storage.put_bytes(vectors_key, buffer.getvalue())
    return index


def load_index(storage: Storage, prefix: str) -> RagIndex:
    chunks_key, vectors_key = index_keys(prefix)
    data = storage.get_json(chunks_key)
    chunks = [Chunk(**{k: v for k, v in item.items() if k != "digest"}) for item in data["chunks"]]
    index = RagIndex(
        chunks=chunks,
        embedding_model=data.get("embedding_model", ""),
        embedding_error=data.get("embedding_error", ""),
    )
    if index.embedding_model and storage.exists(vectors_key):
        matrix = np.load(io.BytesIO(storage.get_bytes(vectors_key)))
        if len(matrix) == len(chunks):
            index.embeddings = matrix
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
    allowed = index.positions(roles=roles)
    fused = index.search(settings, queries, allowed=allowed)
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
            if other not in expanded and len(expanded) < keep + 3 and (allowed is None or other in allowed):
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
