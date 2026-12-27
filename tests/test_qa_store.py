"""Agent QA : passages dans PostgreSQL et pgvector, sur une vraie base.

Demande `QA_TEST_DATABASE_URL` (PostgreSQL avec l'extension vector déjà créée) ; sans elle, ces
tests sont ignorés. La table est créée avec le texte exact de la migration de l'API.
"""

import os
import re
import uuid
from pathlib import Path

import pytest

from spec_agent import qa_docs, qa_rag, qa_store

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "backend" / "alembic" / "versions" / "0004_qa_chunks.py"
URL = os.environ.get("QA_TEST_DATABASE_URL", "")

SPEC = """# Portail

## Connexion

Le mot de passe compte au moins 12 caractères. Après 5 échecs le compte est bloqué.

## Virements

Un virement est plafonné à 3 000 euros par jour. Au-delà, la demande est refusée.
"""
CONTEXT = """# Sécurité

## Plafonds

Le plafond de virement des comptes professionnels est de 10 000 euros par jour.

## Mots de passe

Le mot de passe contient une majuscule et un chiffre.
"""


def table_sql() -> str:
    return re.search(r'TABLE = """(.*?)"""', MIGRATION.read_text(), re.DOTALL).group(1)


def test_worker_columns_match_the_migration():
    declared = set(re.findall(r"^\s{4}([a-z_]+) ", table_sql(), re.MULTILINE))
    assert set(qa_store.COLUMNS) <= declared, set(qa_store.COLUMNS) - declared
    assert "REFERENCES qa_campaigns (id) ON DELETE CASCADE" in table_sql()


@pytest.fixture
def store():
    if not URL:
        pytest.skip("QA_TEST_DATABASE_URL non renseigné")
    import psycopg

    schema = f"qa_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(URL, autocommit=True) as connection:
        connection.execute(f"CREATE SCHEMA {schema}")
        connection.execute(f"SET search_path TO {schema}, public")
        connection.execute("CREATE TABLE qa_campaigns (id VARCHAR(32) PRIMARY KEY)")
        connection.execute(table_sql())
        connection.execute("CREATE INDEX ON qa_chunks USING GIN (tsv)")
        connection.execute("INSERT INTO qa_campaigns VALUES ('c1'), ('c2')")
    separator = "&" if "?" in URL else "?"
    yield qa_store.PgChunkStore(f"{URL}{separator}options=-csearch_path%3D{schema},public"), schema
    with psycopg.connect(URL, autocommit=True) as connection:
        connection.execute(f"DROP SCHEMA {schema} CASCADE")


def _chunks():
    spec = qa_docs.chunk_document("spec", "spec.md", "spec", qa_docs.split_sections(SPEC))
    context = qa_docs.chunk_document("ctx", "securite.md", "context", qa_docs.split_sections(CONTEXT))
    return spec, context


def _write(store, campaign, chunks, vectors=None, model=""):
    store.replace_document(campaign, chunks[0].doc_id, chunks, [qa_rag.search_text(c) for c in chunks], vectors, model)


def test_chunks_are_written_read_back_and_replaced(store):
    store, _ = store
    spec, context = _chunks()
    _write(store, "c1", spec, [[1.0, 0.0, 0.0]] * len(spec), "m1")
    _write(store, "c1", context)
    loaded = store.load("c1")
    assert [item.chunk.id for item in loaded] == [c.id for c in spec + context]
    assert loaded[0].chunk == spec[0] and loaded[0].digest == spec[0].digest
    assert [item.embedded for item in loaded] == [True] * len(spec) + [False] * len(context)
    assert store.vectors("c1", "m1")[spec[0].digest] == [1.0, 0.0, 0.0] and store.vectors("c1", "autre") == {}
    # La phrase de contexte d'un passage est gardée avec lui et compte dans ses mots.
    spec[1].context = "Durée de la session du portail client."
    _write(store, "c1", spec)
    again = {item.chunk.id: item for item in store.load("c1")}
    assert again[spec[1].id].chunk.context == spec[1].context and again[spec[1].id].digest == spec[1].digest
    assert again[spec[0].id].chunk.context == ""
    assert store.search_words("c1", ["duree", "portail"], 5)[0] == ("spec", 1)
    _write(store, "c1", spec[:1])
    assert store.count("c1") == 1 + len(context)
    store.keep_documents("c1", ["ctx"])
    assert {item.chunk.doc_id for item in store.load("c1")} == {"ctx"}


def test_word_search_ranks_the_matching_passage_and_filters_by_role(store):
    store, _ = store
    spec, context = _chunks()
    _write(store, "c1", spec)
    _write(store, "c1", context)
    found = store.search_words("c1", qa_rag.tokenize("virement plafonné, demande refusée"), 5)
    assert found[0] == ("spec", 1)
    only_context = store.search_words("c1", qa_rag.tokenize("plafond virement euros"), 5, roles=("context",))
    assert only_context and all(doc == "ctx" for doc, _ in only_context)
    assert store.search_words("c1", [], 5) == [] and store.search_words("c1", ["introuvable"], 5) == []
    assert store.search_words("c1", ["a'); DROP TABLE qa_chunks; --"], 5) == []


def test_a_rare_word_weighs_more_than_a_word_found_everywhere(store):
    store, _ = store
    texts = [
        "Le système contrôle la demande. Le système répond. Le système journalise. Le système notifie.",
        "Le système refuse un IBAN trop court.",
        "Le système affiche le solde. Le système affiche l'historique.",
    ]
    chunks = [
        qa_docs.Chunk(id=f"d:{n}", doc_id="d", filename="s.md", role="spec", section_id="s", section_title="S", path="S", text=text)
        for n, text in enumerate(texts)
    ]
    _write(store, "c1", chunks)
    found = store.search_words("c1", qa_rag.tokenize("le système vérifie l'IBAN"), 3)
    assert found[0] == ("d", 1), "le passage qui porte le mot rare passe devant ceux qui répètent le mot commun"
    assert len(found) == 3


def test_vector_search_orders_by_cosine_distance_and_ignores_other_models(store):
    store, _ = store
    spec, context = _chunks()
    _write(store, "c1", spec, [[1.0, 0.0], [0.0, 1.0]][: len(spec)], "m1")
    _write(store, "c1", context, [[0.6, 0.8]] * len(context), "m1")
    assert store.search_vector("c1", "m1", [0.0, 1.0], 1) == [("spec", 1)]
    assert store.search_vector("c1", "m1", [0.0, 1.0], 5, roles=("context",))[0][0] == "ctx"
    assert store.search_vector("c1", "autre-modele", [0.0, 1.0], 5) == []


def test_campaigns_are_isolated_and_deleted_with_their_campaign(store):
    store, schema = store
    import psycopg

    spec, _ = _chunks()
    _write(store, "c1", spec)
    _write(store, "c2", spec)
    assert store.search_words("c2", ["virement"], 5) == [("spec", 1)] and store.count("c1") == len(spec)
    with psycopg.connect(URL, autocommit=True) as connection:
        connection.execute(f"DELETE FROM {schema}.qa_campaigns WHERE id = 'c1'")
    assert store.count("c1") == 0 and store.count("c2") == len(spec)


def test_missing_table_and_unreachable_database_are_explained():
    if not URL:
        pytest.skip("QA_TEST_DATABASE_URL non renseigné")
    separator = "&" if "?" in URL else "?"
    with pytest.raises(qa_store.StoreError, match="qa_chunks"):
        qa_store.PgChunkStore(f"{URL}{separator}options=-csearch_path%3Dpg_catalog").count("c1")
    with pytest.raises(qa_store.StoreError, match="ne répond pas"):
        qa_store.PgChunkStore("postgresql://nobody:x@127.0.0.1:1/none").count("c1")
    with pytest.raises(qa_store.StoreError, match="QA_DATABASE_URL"):
        qa_store.PgChunkStore("")


def test_index_built_on_the_database_reuses_vectors_and_survives_a_reload(store, monkeypatch):
    import numpy as np

    from spec_agent.config import load_settings

    store, _ = store
    settings = load_settings()
    settings = type(settings)(**{**settings.__dict__, "embedding_model": "openai/embed"})
    calls = []

    def fake_embed(_settings, texts):
        calls.append(len(texts))
        return np.eye(len(texts), 8, dtype=np.float32)

    monkeypatch.setattr(qa_rag, "embed_texts", fake_embed)
    spec, context = _chunks()
    built = qa_rag.build_index(settings, store, "c1", spec)
    assert built.mode == "hybride" and calls == [len(spec)]
    qa_rag.build_index(settings, store, "c1", spec + context)
    assert calls == [len(spec), len(context)], "le document inchangé n'est pas recalculé"
    loaded = qa_rag.load_index(settings, store, "c1")
    assert loaded.mode == "hybride" and len(loaded.chunks) == len(spec) + len(context)
    best = loaded.search(settings, ["plafond des comptes professionnels"], query_vectors=np.eye(1, 8, dtype=np.float32))
    assert loaded.chunks[best[0][0]].doc_id in ("spec", "ctx") and best
