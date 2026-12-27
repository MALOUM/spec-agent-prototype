"""Agent QA : ingestion des documents, phrases de contexte des passages et découpage par Docling."""

import json
import re
import time

import pytest

from spec_agent import qa, qa_docs, qa_rag
from test_qa import CONTEXT, SPEC, MemoryStorage, _settings, campaign, mock_llm  # noqa: F401 - fixtures partagées


def _chunks(text=SPEC, doc_id="spec", filename="spec.md"):
    sections = qa_docs.split_sections(text)
    return sections, qa_docs.chunk_document(doc_id, filename, "spec", sections)


# -- phrase de contexte ------------------------------------------------------------------


def test_the_context_sentence_is_indexed_with_the_chunk_but_is_not_its_text():
    _, chunks = _chunks()
    chunk = chunks[0]
    bare, key = chunk.digest, chunk.key
    assert chunk.searchable == chunk.located and bare == key, "sans phrase de contexte, rien ne change"
    chunk.context = "Règles de connexion du portail client."
    assert chunk.searchable.splitlines()[:2] == ["spec.md > Connexion", "Règles de connexion du portail client."]
    assert chunk.searchable.endswith(chunk.text) and "Règles de connexion du portail" not in chunk.text
    assert chunk.key == key and chunk.digest != bare, "la clé de la phrase ne dépend pas d'elle, l'empreinte indexée si"
    assert "portail" in qa_rag.search_text(chunk)


def test_each_chunk_gets_a_sentence_written_with_the_whole_document_in_view(monkeypatch):
    sections, chunks = _chunks()
    many = chunks * 6  # plusieurs lots
    running, calls = [], []

    def fake(settings, model, system, user, limit, name, **more):
        calls.append((len(running), more.get("context", ""), user, model, more.get("reasoning")))
        running.append(1)
        time.sleep(0.03)
        running.pop()
        numbers = [int(n) for n in re.findall(r'<passage n="(\d+)"', user)]
        answer = [{"n": n, "contexte": f"  Phrase   du passage {n}. "} for n in numbers] + [{"n": 99, "contexte": "inconnu"}, "illisible"]
        return json.dumps({"contextes": answer}), {"inputTokens": 100}

    monkeypatch.setattr(qa_rag, "_complete", fake)
    settings = _settings(llm_model_review="openai/petit")
    contexts, usage = qa_rag.contextualize(settings, "spec.md", sections, many, "français")
    batches = -(-len(many) // qa_rag.CONTEXT_BATCH)
    assert len(calls) == batches >= 2 and usage == {"inputTokens": 100 * batches}
    assert calls[0][0] == 0, "le premier lot part seul et écrit le cache"
    assert len({context for _, context, *_ in calls}) == 1 and "## Connexion" in calls[0][1] and "## Virements" in calls[0][1]
    assert all(user.startswith("Passages à situer") and model == "openai/petit" and reasoning == "none" for _, _, user, model, reasoning in calls)
    assert set(contexts) == {chunk.key for chunk in chunks} and all(value.startswith("Phrase du passage") for value in contexts.values())


def test_a_bad_answer_leaves_the_chunks_indexed_by_their_headings(monkeypatch):
    sections, chunks = _chunks()
    answers = iter(["pas du json", json.dumps({"contextes": [{"n": 0, "contexte": ""}, {"n": "x"}]})])
    monkeypatch.setattr(qa_rag, "_complete", lambda *a, **k: (next(answers), {"inputTokens": 1}))
    assert qa_rag.contextualize(_settings(), "spec.md", sections, chunks, "français") == ({}, {})
    assert qa_rag.contextualize(_settings(), "spec.md", sections, chunks, "français")[0] == {}
    monkeypatch.setattr(qa_rag, "_complete", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("modèle indisponible")))
    assert qa_rag.contextualize(_settings(), "spec.md", sections, chunks, "français") == ({}, {})


def test_ingestion_situates_every_chunk_once_and_counts_the_tokens(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_chunk_context": True})
    real = qa_rag._complete
    calls = []
    monkeypatch.setattr(qa_rag, "_complete", lambda *a, **k: (calls.append(a[5]), real(*a, **k))[1])
    index = qa.ingest_documents(settings, storage, "c1", documents, language="français")
    assert calls.count("contexte des passages") == 2, "un lot par document"
    assert all(chunk.context.startswith("Passage situé dans « ") for chunk in index.chunks)
    assert index.usage.get("inputTokens", 0) > 0
    ingest = storage.get_json("qa/c1/ingest.json")
    assert ingest["situated"] == ingest["chunks"] == len(index.chunks) and ingest["chunkers"] == {"spec.md": "docling", "securite.md": "docling"}
    saved = storage.get_json("qa/c1/documents/spec/contexts.json")["contexts"]
    assert set(saved) == {chunk.key for chunk in index.chunks if chunk.doc_id == "spec"}
    # Les passages en base portent la phrase, et la recherche par les mots la trouve.
    stored = storage.store.load("c1")
    assert [item.chunk.context for item in stored] == [chunk.context for chunk in index.chunks]
    assert [item.digest for item in stored] == [chunk.digest for chunk in index.chunks]
    assert index.search(settings, ["situé"]) != []
    # Nouvelle tâche : aucune phrase n'est redemandée et aucun document n'est réécrit.
    calls.clear()
    writes = list(storage.store.writes)
    again = qa.ingest_documents(settings, storage, "c1", documents, language="français")
    assert calls.count("contexte des passages") == 0 and again.usage == {} and storage.store.writes == writes
    assert [chunk.context for chunk in again.chunks] == [chunk.context for chunk in index.chunks]


def test_extraction_adds_the_tokens_spent_on_context_sentences(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    off = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    plain = storage.get_json("qa/c1/requirements.json")["usage"]["inputTokens"]
    assert off["chunks"] > 1
    other = MemoryStorage()
    other.put_text("qa/c2/documents/spec/original.md", SPEC)
    other.store = storage.store
    on = type(settings)(**{**settings.__dict__, "qa_chunk_context": True})
    qa.extract_requirements(on, other, "c2", [{**documents[0], "key": "qa/c2/documents/spec/original.md"}], "français")
    assert other.get_json("qa/c2/requirements.json")["usage"]["inputTokens"] > plain


def test_a_single_chunk_or_an_oversized_document_is_not_situated(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    on = type(settings)(**{**settings.__dict__, "qa_chunk_context": True, "qa_context_max_chars": 100})
    monkeypatch.setattr(qa_rag, "contextualize", lambda *a, **k: pytest.fail("aucun appel attendu"))
    index = qa.ingest_documents(on, storage, "c1", documents, language="français")
    assert all(chunk.context == "" for chunk in index.chunks) and storage.get_json("qa/c1/ingest.json")["situated"] == 0
    short = MemoryStorage()
    short.store = storage.store
    short.put_text("qa/c3/doc.md", "# Note\n\nLe système refuse un montant négatif.")
    on = type(settings)(**{**settings.__dict__, "qa_chunk_context": True})
    one = qa.ingest_documents(on, short, "c3", [{"id": "n", "key": "qa/c3/doc.md", "filename": "note.md", "role": "spec"}])
    assert len(one.chunks) == 1 and one.chunks[0].context == ""


# -- découpage par Docling -----------------------------------------------------------------


def test_docling_pieces_are_attached_to_the_sections_of_the_document():
    sections = [
        qa_docs.DocSection(id="preambule", index=0, title="Préambule", text="Objet du document."),
        qa_docs.DocSection(id="connexion", index=1, title="1. Connexion", text="…"),
        qa_docs.DocSection(id="virements", index=2, title="Virements", text="…"),
        qa_docs.DocSection(id="connexion-2", index=3, title="1. Connexion", text="…"),
    ]
    pieces = [
        {"headings": ["Portail client"], "text": "Objet du document."},
        {"headings": ["Portail client", "1. Connexion"], "text": "Le mot de passe compte 12 caractères."},
        {"headings": ["Portail client", "1. connexion ", "Session"], "text": "La session expire après 120 minutes."},
        {"headings": ["Portail client", "Virements", "Plafonds"], "text": "| Profil | Plafond |\n|---|---|\n| Client | 3 000 |"},
        {"headings": ["Portail client", "1. Connexion"], "text": "Rappel : blocage après 5 échecs."},
        {"headings": [], "text": "   "},
        {"headings": ["Annexe inconnue"], "text": "Glossaire."},
    ]
    chunks = qa_docs.chunks_from_pieces("d1", "spec.pdf", "spec", sections, pieces)
    assert [(c.id, c.section_id, c.path) for c in chunks] == [
        ("d1:0", "preambule", "Préambule > Portail client"),
        ("d1:1", "connexion", "1. Connexion"),
        ("d1:2", "connexion", "1. Connexion > Session"),
        ("d1:3", "virements", "Virements > Plafonds"),
        ("d1:4", "connexion-2", "1. Connexion"),  # même titre, plus loin : la section suivante de ce nom
        ("d1:5", "connexion-2", "1. Connexion > Annexe inconnue"),
    ]
    assert chunks[3].text.startswith("| Profil | Plafond |") and all(c.filename == "spec.pdf" and c.role == "spec" for c in chunks)


def test_the_docling_chunker_follows_the_structure_and_repeats_table_headers():
    pytest.importorskip("semchunk")
    doc_types = pytest.importorskip("docling_core.types.doc")
    document = doc_types.DoclingDocument(name="spec")
    document.add_title("Portail client")
    document.add_heading("Connexion", level=1)
    document.add_text(label=doc_types.DocItemLabel.TEXT, text="Le compte est bloqué après cinq échecs de connexion. " * 40)
    document.add_heading("Mot de passe", level=2)
    document.add_text(label=doc_types.DocItemLabel.TEXT, text="Douze caractères au moins.")
    document.add_text(label=doc_types.DocItemLabel.TEXT, text="Renouvelé tous les 90 jours.")
    rows = [["Profil", "Plafond"]] + [[f"Profil {n}", f"Plafond de {n} 000 euros par jour et par compte"] for n in range(40)]
    cells = [
        doc_types.TableCell(
            text=text, start_row_offset_idx=r, end_row_offset_idx=r + 1, start_col_offset_idx=c, end_col_offset_idx=c + 1, column_header=r == 0
        )
        for r, row in enumerate(rows)
        for c, text in enumerate(row)
    ]
    document.add_heading("Virements", level=1)
    document.add_table(data=doc_types.TableData(table_cells=cells, num_rows=len(rows), num_cols=2))
    qa_docs._docling_chunker.cache_clear()
    pieces = qa_docs.docling_pieces(document)
    assert all(len(piece["text"]) <= qa_docs.CHUNK_CHARS * 1.5 for piece in pieces), "aucun passage au-delà de la taille visée"
    long_text = [piece for piece in pieces if piece["headings"] == ["Portail client", "Connexion"]]
    assert len(long_text) >= 2, "un long paragraphe est découpé"
    small = [piece for piece in pieces if piece["headings"][-1] == "Mot de passe"]
    assert len(small) == 1 and "Douze caractères" in small[0]["text"] and "90 jours" in small[0]["text"], "petits éléments réunis"
    tables = [piece for piece in pieces if piece["headings"][-1] == "Virements"]
    assert len(tables) >= 2 and all("Profil" in piece["text"].splitlines()[0] and "Plafond" in piece["text"].splitlines()[0] for piece in tables)
    assert sum(len(re.findall(r"\| Profil \d+ ", piece["text"])) for piece in tables) == 40, "chaque ligne du tableau figure une fois"
    # Rattachés aux sections tirées du Markdown du même document.
    sections = [
        qa_docs.DocSection(id="connexion", index=0, title="Connexion", text="…"),
        qa_docs.DocSection(id="virements", index=1, title="Virements", text="…"),
    ]
    chunks = qa_docs.chunks_from_pieces("d", "spec.pdf", "spec", sections, pieces)
    assert {c.section_id for c in chunks} == {"connexion", "virements"} and "Connexion > Mot de passe" in {c.path for c in chunks}


def test_a_document_read_by_docling_keeps_its_chunks_and_another_is_cut_here(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    pieces = [
        {"headings": ["Portail client", "Connexion"], "text": "Le mot de passe compte au moins 12 caractères."},
        {"headings": ["Portail client", "Virements"], "text": "Un virement est plafonné à 3 000 euros par jour."},
    ]

    def fake_read(_settings, filename, data, cache=None):
        if filename == "spec.md":
            return SPEC, {"reader": "docling", "ocr": False, "pages": 2, "tables": 0, "fallback": "", "pieces": pieces}
        return CONTEXT, {"reader": "simple", "ocr": False, "pages": 0, "tables": 0, "fallback": "", "pieces": []}

    monkeypatch.setattr(qa, "read_document", fake_read)
    index = qa.ingest_documents(settings, storage, "c1", documents)
    spec = [chunk for chunk in index.chunks if chunk.doc_id == "spec"]
    assert [(chunk.section_id, chunk.text) for chunk in spec] == [("connexion", pieces[0]["text"]), ("virements", pieces[1]["text"])]
    assert len([chunk for chunk in index.chunks if chunk.doc_id == "ctx"]) >= 2
    meta = storage.get_json("qa/c1/documents/spec/meta.json")
    assert meta["chunker"] == "docling" and "pieces" not in meta and storage.get_json("qa/c1/documents/ctx/meta.json")["chunker"] == "simple"
    assert storage.get_json("qa/c1/ingest.json")["chunkers"] == {"spec.md": "docling", "securite.md": "simple"}
    # Nouvelle tâche : le document n'est pas relu, ses passages découpés par Docling sont repris.
    monkeypatch.setattr(qa, "read_document", lambda *a, **k: pytest.fail("document déjà lu"))
    again = qa.ingest_documents(settings, storage, "c1", documents)
    assert [chunk.text for chunk in again.chunks] == [chunk.text for chunk in index.chunks]


# -- mesure contre un jeu de référence -----------------------------------------------------


def _eval_tool():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "qa_eval.py"
    spec = importlib.util.spec_from_file_location("qa_eval", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, path.parents[1] / "eval" / "qa"


def _found(rid, statement, *quotes):
    sources = [{"quote": quote} for quote in quotes]
    return {"id": rid, "statement": statement, "source": sources[0], **({"sources": sources} if len(sources) > 1 else {})}


def test_recall_and_precision_are_measured_against_the_reference():
    tool, folder = _eval_tool()
    expected = tool.load_expected(folder / "exemple" / "attendu.json")
    assert len(expected) == 6 and tool.cases(folder) == [("exemple", folder / "exemple" / "spec.md", folder / "exemple" / "attendu.json")]
    found = [
        # Autres mots, même phrase du document : reconnue par l'extrait.
        _found("EX-001", "Authentification par courriel et secret.", "L'utilisateur se connecte avec son adresse électronique et son mot de passe."),
        # Extrait absent, énoncé proche : reconnue par l'énoncé.
        _found("EX-002", "Le mot de passe compte 12 caractères au moins.", ""),
        # Exigence fusionnée : l'une de ses sources cite la phrase attendue.
        _found("EX-003", "Blocage temporaire du compte.", "Rappel du blocage", "Après 5 échecs en 15 minutes, le compte est bloqué pendant 15 minutes"),
        _found("EX-004", "Un virement est plafonné à 3 000 euros par jour.", "Un virement est plafonné à 3 000 euros par jour"),
        # Deux exigences relevées pour la même attendue : une seule compte.
        _found("EX-005", "Le plafond de virement est de 3 000 euros par jour.", "Un virement est plafonné à 3 000 euros par jour"),
        _found("EX-006", "Le projet a commencé en 2019.", "Ce chapitre retrace l'histoire du projet"),
    ]
    result = tool.score(expected, found)
    assert (result["expected"], result["found"], result["matched"]) == (6, 6, 4)
    assert result["recall"] == 0.667 and result["precision"] == 0.667 and result["f1"] == 0.667
    assert result["missed"] == [expected[3]["enonce"], expected[5]["enonce"]]
    assert [item["id"] for item in result["extra"]] == ["EX-005", "EX-006"]
    assert tool.score([], []) == {**tool.score([], []), "recall": 1.0, "precision": 1.0}
    assert tool.score(expected, [])["recall"] == 0.0 and tool.score(expected, [])["precision"] == 0.0
    # Un extrait de trois mots ne prouve rien.
    assert tool.match({"enonce": "Règle A", "extrait": "le compte est"}, _found("X", "Autre chose.", "le compte est")) == 0.0


def test_the_score_command_reads_requirements_and_fails_under_the_minimum(tmp_path, capsys):
    tool, folder = _eval_tool()
    requirements = tmp_path / "exigences.json"
    requirements.write_text(json.dumps([_found("EX-001", "La session expire après 120 minutes d'inactivité.", "")]), encoding="utf-8")
    out = tmp_path / "rapport.json"
    reference = str(folder / "exemple" / "attendu.json")
    assert tool.main(["score", reference, str(requirements), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "rappel 17% (1/6), précision 100% (1/1)" in printed and "manquée : Un virement est plafonné" in printed
    assert json.loads(out.read_text(encoding="utf-8"))["exemple"]["matched"] == 1
    assert tool.main(["score", reference, str(requirements), "--min-recall", "0.9"]) == 1
    assert "sous le minimum demandé (90%)" in capsys.readouterr().out
