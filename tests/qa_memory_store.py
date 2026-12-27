"""Base des passages en mémoire, pour les tests qui n'ont pas besoin de PostgreSQL.

Même contrat que `qa_store.PgChunkStore` : la vraie base est testée dans `test_qa_store.py`.
"""

from __future__ import annotations

import math

from spec_agent.qa_store import StoredChunk


class MemoryChunkStore:
    def __init__(self) -> None:
        # (campagne, document) -> [(passage, mots, vecteur, modèle)]
        self.rows: dict[tuple[str, str], list[tuple]] = {}
        self.writes: list[str] = []

    def _all(self, campaign_id: str, roles: tuple[str, ...] = ()):
        for (campaign, _doc), rows in self.rows.items():
            if campaign == campaign_id:
                for position, row in enumerate(rows):
                    if not roles or row[0].role in roles:
                        yield position, row

    def load(self, campaign_id: str) -> list[StoredChunk]:
        return [
            StoredChunk(chunk=chunk, position=position, digest=chunk.digest, embedding_model=model, embedded=vector is not None)
            for position, (chunk, _words, vector, model) in self._all(campaign_id)
        ]

    def vectors(self, campaign_id: str, model: str) -> dict[str, list[float]]:
        return {
            chunk.digest: list(vector)
            for _, (chunk, _words, vector, row_model) in self._all(campaign_id)
            if vector is not None and row_model == model
        }

    def replace_document(self, campaign_id, doc_id, chunks, search_texts, vectors, model) -> None:
        self.writes.append(doc_id)
        self.rows[(campaign_id, doc_id)] = [
            (chunk, search_texts[n], list(vectors[n]) if vectors is not None else None, model if vectors is not None else "")
            for n, chunk in enumerate(chunks)
        ]

    def keep_documents(self, campaign_id: str, doc_ids: list[str]) -> None:
        for key in [key for key in self.rows if key[0] == campaign_id and key[1] not in doc_ids]:
            del self.rows[key]

    def search_vector(self, campaign_id, model, vector, limit, roles=()):
        scored = []
        for position, (chunk, _words, stored, row_model) in self._all(campaign_id, roles):
            if stored is None or row_model != model:
                continue
            norm = math.sqrt(sum(a * a for a in stored)) * math.sqrt(sum(b * b for b in vector)) or 1.0
            scored.append((-sum(a * b for a, b in zip(stored, vector)) / norm, chunk.doc_id, position))
        return [(doc_id, position) for _, doc_id, position in sorted(scored)[:limit]]

    def search_words(self, campaign_id, words, limit, roles=()):
        wanted = set(words)
        scored = []
        for position, (chunk, text, _vector, _model) in self._all(campaign_id, roles):
            tokens = text.split()
            hits = sum(1 for token in tokens if token in wanted)
            if hits:
                scored.append((-len(wanted & set(tokens)), -hits / (1 + math.log(len(tokens))), chunk.doc_id, position))
        return [(doc_id, position) for *_, doc_id, position in sorted(scored)[:limit]]

    def count(self, campaign_id: str) -> int:
        return sum(1 for _ in self._all(campaign_id))
