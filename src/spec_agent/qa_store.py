"""Agent QA : passages des documents dans PostgreSQL (extension pgvector).

Une ligne par passage dans la table `qa_chunks` : son texte, son chemin de titres, son vecteur
(quand un modèle d'embeddings est configuré), ses mots normalisés pour la recherche lexicale et
la phrase qui le situe dans son document (comptée dans les mots et dans le vecteur).
La table est créée par les migrations de l'API (`0004_qa_chunks`) ; le worker est le seul à y
écrire. Toute requête est limitée à une campagne.

Deux recherches, toutes deux faites par la base :

- par le **sens** : distance cosinus entre le vecteur de la requête et celui des passages
  (parcours exact : quelques milliers de passages par campagne, pas besoin d'index approché) ;
- par les **mots** : recherche plein texte sur les mots normalisés (sans accents ni mots vides),
  chaque mot pesant selon sa rareté dans la campagne.

Les vecteurs voyagent sous leur forme texte (`[0.1,0.2]`) : aucun adaptateur à installer.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Protocol, Sequence

from .config import Settings
from .qa_docs import Chunk

# Colonnes de `qa_chunks` écrites ou lues par le worker : contrat avec la migration de l'API.
COLUMNS = (
    "campaign_id",
    "doc_id",
    "role",
    "filename",
    "section_id",
    "section_title",
    "path",
    "position",
    "text",
    "context",
    "digest",
    "search_text",
    "embedding",
    "embedding_model",
    "tsv",
)


class StoreError(RuntimeError):
    """Base des passages inutilisable : le message est écrit pour l'utilisateur."""


@dataclass
class StoredChunk:
    chunk: Chunk
    position: int
    digest: str
    embedding_model: str
    embedded: bool


def vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(value):.7g}" for value in vector) + "]"


class ChunkStore(Protocol):
    def load(self, campaign_id: str) -> list[StoredChunk]: ...

    def vectors(self, campaign_id: str, model: str) -> dict[str, list[float]]: ...

    def replace_document(
        self,
        campaign_id: str,
        doc_id: str,
        chunks: list[Chunk],
        search_texts: list[str],
        vectors: list[Sequence[float]] | None,
        model: str,
    ) -> None: ...

    def keep_documents(self, campaign_id: str, doc_ids: list[str]) -> None: ...

    def search_vector(
        self, campaign_id: str, model: str, vector: Sequence[float], limit: int, roles: tuple[str, ...] = ()
    ) -> list[tuple[str, int]]: ...

    def search_words(
        self, campaign_id: str, words: list[str], limit: int, roles: tuple[str, ...] = ()
    ) -> list[tuple[str, int]]: ...

    def count(self, campaign_id: str) -> int: ...


class PgChunkStore:
    """Passages dans PostgreSQL. Une connexion courte par opération : les tâches sont rares et longues."""

    def __init__(self, url: str) -> None:
        if not url:
            raise StoreError(
                "La base des passages n'est pas configurée : renseignez QA_DATABASE_URL (PostgreSQL avec pgvector)."
            )
        # Tolère l'adresse au format SQLAlchemy de l'API.
        self._url = url.replace("postgresql+asyncpg://", "postgresql://").replace("postgresql+psycopg://", "postgresql://")

    @contextmanager
    def _connect(self) -> Iterator["psycopg.Connection"]:  # type: ignore[name-defined]  # noqa: F821
        import psycopg

        try:
            connection = psycopg.connect(self._url, connect_timeout=10)
        except psycopg.OperationalError as exc:
            raise StoreError(f"La base des passages ne répond pas ({' '.join(str(exc).split())[:160]}).") from exc
        try:
            with connection:
                yield connection
        except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedObject, psycopg.errors.UndefinedFunction) as exc:
            raise StoreError(
                "La table des passages (qa_chunks) ou l'extension pgvector manque dans la base : "
                "démarrez l'API pour appliquer les migrations, sur un PostgreSQL avec pgvector."
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _roles(roles: tuple[str, ...]) -> list[str] | None:
        return list(roles) if roles else None

    def load(self, campaign_id: str) -> list[StoredChunk]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT doc_id, filename, role, section_id, section_title, path, text, context, position, digest, "
                "embedding_model, embedding IS NOT NULL FROM qa_chunks WHERE campaign_id = %s ORDER BY id",
                (campaign_id,),
            ).fetchall()
        return [
            StoredChunk(
                chunk=Chunk(
                    id=f"{doc_id}:{position}",
                    doc_id=doc_id,
                    filename=filename,
                    role=role,
                    section_id=section_id,
                    section_title=section_title,
                    path=path,
                    text=text,
                    context=context,
                ),
                position=position,
                digest=digest.strip(),
                embedding_model=model,
                embedded=embedded,
            )
            for doc_id, filename, role, section_id, section_title, path, text, context, position, digest, model, embedded in rows
        ]

    def vectors(self, campaign_id: str, model: str) -> dict[str, list[float]]:
        """Vecteurs déjà calculés avec ce modèle, par empreinte de passage."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT digest, embedding::text FROM qa_chunks "
                "WHERE campaign_id = %s AND embedding_model = %s AND embedding IS NOT NULL",
                (campaign_id, model),
            ).fetchall()
        return {digest.strip(): json.loads(text) for digest, text in rows}

    def replace_document(
        self,
        campaign_id: str,
        doc_id: str,
        chunks: list[Chunk],
        search_texts: list[str],
        vectors: list[Sequence[float]] | None,
        model: str,
    ) -> None:
        rows = [
            (
                campaign_id,
                doc_id,
                chunk.role,
                chunk.filename[:200],
                chunk.section_id[:200],
                chunk.section_title[:200],
                chunk.path,
                position,
                chunk.text,
                chunk.context,
                chunk.digest,
                search_texts[position],
                vector_literal(vectors[position]) if vectors is not None else None,
                model if vectors is not None else "",
            )
            for position, chunk in enumerate(chunks)
        ]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM qa_chunks WHERE campaign_id = %s AND doc_id = %s", (campaign_id, doc_id))
            cursor.executemany(
                "INSERT INTO qa_chunks (campaign_id, doc_id, role, filename, section_id, section_title, path, "
                "position, text, context, digest, search_text, embedding, embedding_model) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                rows,
            )

    def keep_documents(self, campaign_id: str, doc_ids: list[str]) -> None:
        """Retire les passages des documents qui ne font plus partie de la campagne."""
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM qa_chunks WHERE campaign_id = %s AND NOT (doc_id = ANY(%s))", (campaign_id, doc_ids)
            )

    def search_vector(
        self, campaign_id: str, model: str, vector: Sequence[float], limit: int, roles: tuple[str, ...] = ()
    ) -> list[tuple[str, int]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT doc_id, position FROM qa_chunks "
                "WHERE campaign_id = %s AND embedding_model = %s AND embedding IS NOT NULL "
                "AND (%s::text[] IS NULL OR role = ANY(%s)) "
                "ORDER BY embedding <=> %s::vector, id LIMIT %s",
                (campaign_id, model, self._roles(roles), self._roles(roles), vector_literal(vector), limit),
            ).fetchall()
        return [(doc_id, position) for doc_id, position in rows]

    def search_words(
        self, campaign_id: str, words: list[str], limit: int, roles: tuple[str, ...] = ()
    ) -> list[tuple[str, int]]:
        words = [word for word in dict.fromkeys(words) if word.replace("_", "").isalnum()][:64]
        if not words:
            return []
        # Un passage qui contient l'un des mots est candidat. Chaque mot compte selon sa rareté dans
        # la campagne (poids IDF, comme BM25) et sa fréquence dans le passage, rapportée à la
        # longueur de celui-ci (`ts_rank`, normalisation 1) : un terme précis, un code ou un nom
        # de champ pèse plus qu'un mot présent partout.
        with self._connect() as connection:
            rows = connection.execute(
                "WITH terms AS (SELECT to_tsquery('simple', word) AS query FROM unnest(%s::text[]) AS word), "
                "total AS (SELECT count(*)::float AS n FROM qa_chunks WHERE campaign_id = %s), "
                "weights AS ("
                "  SELECT terms.query, ln(1 + (total.n - count(c.id) + 0.5) / (count(c.id) + 0.5)) AS idf "
                "  FROM terms CROSS JOIN total JOIN qa_chunks c ON c.campaign_id = %s AND c.tsv @@ terms.query "
                "  GROUP BY terms.query, total.n) "
                "SELECT c.doc_id, c.position FROM qa_chunks c JOIN weights ON c.tsv @@ weights.query "
                "WHERE c.campaign_id = %s AND (%s::text[] IS NULL OR c.role = ANY(%s)) "
                "GROUP BY c.id, c.doc_id, c.position "
                "ORDER BY sum(weights.idf * ts_rank(c.tsv, weights.query, 1)) DESC, c.id LIMIT %s",
                (words, campaign_id, campaign_id, campaign_id, self._roles(roles), self._roles(roles), limit),
            ).fetchall()
        return [(doc_id, position) for doc_id, position in rows]

    def count(self, campaign_id: str) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT count(*) FROM qa_chunks WHERE campaign_id = %s", (campaign_id,)).fetchone()
        return int(row[0]) if row else 0


def open_store(settings: Settings) -> ChunkStore:
    return PgChunkStore(settings.qa_database_url)
