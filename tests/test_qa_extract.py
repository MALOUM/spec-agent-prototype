"""Agent QA : extraction en un seul passage ou par parties puis consolidation, lecture par Docling."""

import json
import sys
import types

import pytest

from spec_agent import qa, qa_docs, qa_extract
from test_qa import SPEC, _settings, campaign, mock_llm  # noqa: F401 - fixtures partagées

LONG_SPEC = SPEC + """
## Connexion (rappel)

L'utilisateur se connecte avec son adresse électronique et son mot de passe. Après 5 échecs en
15 minutes, le compte est bloqué pendant 15 minutes.
"""


# -- choix du mode -----------------------------------------------------------------


def test_mode_follows_the_size_of_the_specification():
    assert qa_extract.choose_mode(40_000, 40_000, 250_000) == "single_pass"
    assert qa_extract.choose_mode(40_001, 40_000, 250_000) == "in_context"
    assert qa_extract.choose_mode(250_000, 40_000, 250_000) == "in_context"
    assert qa_extract.choose_mode(250_001, 40_000, 250_000) == "map_reduce"
    assert qa_extract.choose_mode(0, 40_000) == "single_pass" and qa_extract.choose_mode(50_000, 40_000) == "map_reduce"
    assert _settings().qa_single_pass_max_chars == 40_000 and _settings().qa_context_max_chars == 250_000
    assert _settings().qa_extract_passes == 2 and _settings().qa_chunk_context is True


def test_a_short_specification_is_read_in_one_call(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, redis = campaign
    real = qa_extract._complete
    calls = []
    monkeypatch.setattr(qa_extract, "_complete", lambda *a, **k: (calls.append(a[5]), real(*a, **k))[1])
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    assert calls == ["extraction des exigences"], "un seul appel au modèle pour un document sous le seuil"
    data = storage.get_json("qa/c1/requirements.json")
    assert data["extraction"] == {
        "mode": "single_pass", "chars": data["extraction"]["chars"], "threshold": 40_000, "passes": 1,
        "groups": 0, "rechecked": 0, "recovered": 0, "candidates": 6, "merged": 0, "fallback": "",
    }
    assert 0 < data["extraction"]["chars"] <= 40_000 and summary["extraction_mode"] == "single_pass"
    assert {r["source"]["section_id"] for r in data["requirements"]} == {"connexion", "virements", "historique"}
    assert all(r["source"]["quote_found"] for r in data["requirements"])
    # Rejouée, la tâche ne redemande rien au modèle.
    qa.extract_requirements(settings, storage, "c1", documents[:1], "français", attempt=1)
    assert len(calls) == 1


def test_a_truncated_single_pass_falls_back_to_reading_by_parts(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    limit = max(settings.llm_max_tokens, 8000)
    real = qa_extract._complete
    sizes = []

    def fake(*args, **kwargs):
        user = args[3]
        sizes.append(user.count("<section id="))
        if user.count("<section id=") == 3:  # le document entier : réponse coupée
            return '{"exigences": [{"titre": "T", "enonce": "Le sys', {"inputTokens": 1, "outputTokens": limit}
        return real(*args, **kwargs)

    monkeypatch.setattr(qa_extract, "_complete", fake)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (300,))
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    extraction = storage.get_json("qa/c1/requirements.json")["extraction"]
    assert sizes[0] == 3 and sizes.count(3) == 1, "le document entier n'est demandé qu'une fois"
    assert extraction["mode"] == "in_context" and extraction["fallback"] == "truncated" and extraction["groups"] >= 2
    assert summary["requirements"] == 6 and summary["extraction_mode"] == "in_context"


# -- consolidation -----------------------------------------------------------------


def _req(statement, section="s1", **more):
    source = {"doc_id": "d", "filename": "spec.md", "section_id": section, "section_title": section.upper(), "quote": "q", "quote_found": True}
    return {"title": statement[:20], "statement": statement, "type": "fonctionnelle", "priority": "moyenne", "criteria": [], "testable": True, "note": "", "source": source, **more}


def test_similar_statements_are_grouped_and_groups_stay_small():
    statements = [
        "Le compte est bloqué pendant 15 minutes après 5 échecs de connexion.",
        "Un virement est plafonné à 3 000 euros par jour.",
        "Après 5 échecs de connexion, le compte est bloqué 15 minutes.",
        "La session expire après 120 minutes d'inactivité.",
    ]
    pairs = qa_extract.similar_pairs(_settings(embedding_model=""), statements)
    assert [(i, j) for i, j, _ in pairs] == [(0, 2)]
    assert qa_extract.cluster(4, pairs) == [[0, 2]]
    chain = [(n, n + 1, 0.9) for n in range(11)]
    assert max(len(group) for group in qa_extract.cluster(12, chain, limit=4)) == 4


def test_merges_are_checked_before_being_applied():
    allowed = {0, 1, 2, 3}
    answer = {"fusions": [
        {"garder": 0, "fusionner": [0, 2]},
        {"garder": 1, "fusionner": [1, 9]},      # numéro inconnu du lot
        {"garder": 3, "fusionner": [3, 2]},      # 2 déjà fusionné
        {"garder": 1, "fusionner": [1]},         # rien à fusionner
        {"garder": "x", "fusionner": [1, 3]},    # illisible
        "n'importe quoi",
    ]}
    assert qa_extract.check_merges(answer, allowed) == [(0, [0, 2])]
    assert qa_extract.check_merges({"fusions": [{"garder": 3, "fusionner": [1]}]}, allowed) == [(3, [3, 1])]
    assert qa_extract.check_merges("pas un objet", allowed) == [] and qa_extract.check_merges({}, allowed) == []


def test_a_merged_requirement_keeps_every_source_and_nothing_else_changes():
    found = [
        _req("Règle A, version courte.", "s1", criteria=["c1"], priority="basse"),
        _req("Règle B.", "s2"),
        _req("Règle A, version complète et précise.", "s3", criteria=["c1", "c2"], priority="haute", testable=False),
    ]
    merged = qa_extract.merge_requirements(found, [(2, [0, 2])])
    assert [item["statement"] for item in merged] == ["Règle A, version complète et précise.", "Règle B."]
    kept = merged[0]
    assert [source["section_id"] for source in kept["sources"]] == ["s3", "s1"] and kept["source"]["section_id"] == "s3"
    assert kept["criteria"] == ["c1", "c2"] and kept["priority"] == "haute" and kept["testable"] is True and kept["merged_from"] == 2
    assert merged[1] is found[1] and "sources" not in merged[1]
    assert qa_extract.merge_requirements(found, []) == found
    same = qa_extract.dedupe([_req("Règle A.", "s1"), _req("règle a", "s2"), _req("Règle B.", "s2")])
    assert len(same) == 2 and [s["section_id"] for s in same[0]["sources"]] == ["s1", "s2"]


def test_consolidation_only_sends_look_alikes_and_cannot_invent(monkeypatch):
    found = [
        _req("Le compte est bloqué pendant 15 minutes après 5 échecs de connexion.", "s1"),
        _req("Un virement est plafonné à 3 000 euros par jour.", "s2"),
        _req("Après 5 échecs de connexion, le compte est bloqué 15 minutes.", "s3"),
    ]
    sent = []

    def fake(_settings, _model, _system, user, *_a, **_k):
        sent.append(user)
        return json.dumps({"fusions": [{"garder": 0, "fusionner": [0, 2]}, {"garder": 1, "fusionner": [1, 7]}]}), {"inputTokens": 5}

    monkeypatch.setattr(qa_extract, "_complete", fake)
    result, details, usage = qa_extract.consolidate(_settings(embedding_model=""), found, "français")
    assert len(sent) == 1 and 'n="0"' in sent[0] and 'n="2"' in sent[0] and "plafonné" not in sent[0]
    assert [item["statement"] for item in result] == [found[0]["statement"], found[1]["statement"]]
    assert details == {"candidates": 3, "compared": 2, "merged": 1} and usage == {"inputTokens": 5}
    # Rien ne se ressemble : aucun appel au modèle.
    sent.clear()
    alone, details, _ = qa_extract.consolidate(_settings(embedding_model=""), found[:2], "français")
    assert alone == found[:2] and sent == [] and details["merged"] == 0


def test_a_long_specification_is_read_by_parts_with_the_whole_document_then_consolidated(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, redis = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_single_pass_max_chars": 200})
    storage.put_text("qa/c1/documents/spec/original.md", LONG_SPEC)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (300,))
    real = qa_extract._complete
    calls = []

    def spy(*args, **kwargs):
        if args[5] == "extraction des exigences":
            calls.append((kwargs.get("context", ""), args[3], args[2]))
        return real(*args, **kwargs)

    monkeypatch.setattr(qa_extract, "_complete", spy)
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    data = storage.get_json("qa/c1/requirements.json")
    extraction = data["extraction"]
    assert extraction["mode"] == "in_context" and extraction["groups"] == len(calls) >= 3 and extraction["fallback"] == ""
    # Chaque appel reçoit le même document entier, puis sa seule portion.
    contexts = {context for context, _, _ in calls}
    assert len(contexts) == 1 and all(title in next(iter(contexts)) for title in ("## Connexion", "## Virements", "## Connexion (rappel)"))
    assert all(user.startswith("PORTION à analyser") and 1 <= user.count("<section id=") < 4 for _, user, _ in calls)
    assert all("DOCUMENT ENTIER" in system and "seulement celles-là" in system for _, _, system in calls)
    assert extraction["candidates"] == 8 and extraction["merged"] == 2 and summary["requirements"] == 6
    merged = [r for r in data["requirements"] if r.get("merged_from")]
    assert len(merged) == 2 and all(r["merged_from"] == 2 for r in merged)
    assert [s["section_id"] for s in merged[0]["sources"]] == ["connexion", "connexion-rappel"]
    assert [r["id"] for r in data["requirements"]] == [f"EX-{n:03d}" for n in range(1, 7)]
    assert summary["extraction_mode"] == "in_context"


def test_the_first_part_is_read_alone_so_the_others_find_the_document_in_cache(monkeypatch):
    sections = [qa_docs.DocSection(id=f"s{n}", index=n, title=f"Chapitre {n}", text=f"Le système applique la règle {n}. " * 12) for n in range(5)]
    running, seen = [], []

    def fake(settings, document, outline, group, language, whole, **more):
        seen.append((group[0].id, len(running), bool(more.get("context"))))
        running.append(group[0].id)
        import time

        time.sleep(0.05)
        running.remove(group[0].id)
        return [{"statement": f"Règle de {group[0].id}"}], {"inputTokens": 1}

    monkeypatch.setattr(qa, "_extract_group", fake)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (400,))
    from test_qa import MemoryStorage

    found, usage, tally = qa._map(
        _settings(qa_extract_passes=1), MemoryStorage(), "qa/c1", {"id": "d", "filename": "s.md"}, sections, "français", in_context=True
    )
    assert tally == {"groups": 5, "rechecked": 0, "recovered": 0} and len(found) == 5 and usage == {"inputTokens": 5}
    assert seen[0] == ("s0", 0, True), "le premier appel part seul et écrit le cache"
    assert all(context for _, _, context in seen) and max(count for _, count, _ in seen[1:]) >= 1, "les suivants partent en parallèle"


def test_a_part_without_any_requirement_is_read_once_more(monkeypatch):
    long_text = "Ce chapitre décrit le contexte du projet et son organisation. " * 15
    sections = [
        qa_docs.DocSection(id="a", index=0, title="Contexte", text=long_text),
        qa_docs.DocSection(id="c", index=1, title="Règles", text="Le système refuse un montant négatif. " * 25),
        qa_docs.DocSection(id="b", index=2, title="Note", text="Courte note sans règle."),
    ]
    calls = []

    def fake(settings, document, outline, group, language, whole, **more):
        calls.append((group[0].id, more.get("note", "")))
        if group[0].id == "a" and more.get("note"):
            return [{"statement": "Règle retrouvée à la relecture"}], {"inputTokens": 1}
        return ([{"statement": "Règle"}] if group[0].id == "c" else []), {"inputTokens": 1}

    monkeypatch.setattr(qa, "_extract_group", fake)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (950,))
    from test_qa import MemoryStorage

    storage = MemoryStorage()
    settings = _settings(qa_extract_passes=1)
    found, usage, tally = qa._map(settings, storage, "qa/c1", {"id": "d", "filename": "s.md"}, sections, "français")
    assert tally == {"groups": 3, "rechecked": 1, "recovered": 0}
    assert [call for call in calls if call[0] == "a"] == [("a", ""), ("a", qa_extract.RECHECK_NOTE)], "la longue partie vide est relue une fois"
    assert [call for call in calls if call[0] == "b"] == [("b", "")], "une courte partie vide n'est pas relue"
    assert [item["statement"] for item in found] == ["Règle retrouvée à la relecture", "Règle"] and usage == {"inputTokens": 4}
    # Rejouée, la tâche ne redemande rien : les parties lues sont gardées, relecture comprise.
    calls.clear()
    again = qa._map(settings, storage, "qa/c1", {"id": "d", "filename": "s.md"}, sections, "français")
    assert calls == [] and again[0] == found


def test_a_document_too_long_for_the_context_is_read_with_its_outline_only(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_single_pass_max_chars": 200, "qa_context_max_chars": 300})
    storage.put_text("qa/c1/documents/spec/original.md", LONG_SPEC)
    real = qa_extract._complete
    calls = []
    monkeypatch.setattr(qa_extract, "_complete", lambda *a, **k: (calls.append((a[5], k.get("context"), a[3])), real(*a, **k))[1])
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    extracts = [call for call in calls if call[0] == "extraction des exigences"]
    assert summary["extraction_mode"] == "map_reduce" and extracts
    assert all(context is None and "Plan du document :" in user for _, context, user in extracts)
    assert summary["requirements"] == 6


def test_the_shared_document_is_sent_as_a_cached_prefix(monkeypatch):
    import litellm

    from spec_agent import index

    sent = []

    def fake_completion(**kwargs):
        sent.append(kwargs["messages"])
        details = types.SimpleNamespace(cached_tokens=900, cache_creation_tokens=0)
        usage = types.SimpleNamespace(prompt_tokens=1000, completion_tokens=20, prompt_tokens_details=details, cost=None)
        message = types.SimpleNamespace(content='{"exigences": []}')
        return types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setattr(litellm, "completion", fake_completion)
    claude = _settings(llm_model="openai/spec-writer", llm_model_label="anthropic/claude-sonnet-5-5", prompt_cache=True, prompt_cache_strategy="")
    _, counts = index._complete(claude, claude.llm_model, "système", "portion", 100, "extraction", context="document entier")
    content = sent[-1][1]["content"]
    assert content == [
        {"type": "text", "text": "document entier", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "portion"},
    ]
    assert counts == {"inputTokens": 1000, "outputTokens": 20, "cacheReadInputTokens": 900}
    # Autre fournisseur, ou cache coupé : même préfixe, sans marque de cache.
    other = _settings(llm_model="openai/gpt", llm_model_label="openai/gpt", prompt_cache=True, prompt_cache_strategy="")
    index._complete(other, other.llm_model, "système", "portion", 100, "extraction", context="document entier")
    assert sent[-1][1]["content"][0] == {"type": "text", "text": "document entier"}
    off = _settings(llm_model_label="anthropic/claude-sonnet-5-5", prompt_cache=False)
    index._complete(off, off.llm_model, "système", "portion", 100, "extraction", context="document entier")
    assert "cache_control" not in sent[-1][1]["content"][0]
    # Sans contexte : message simple et décompte inchangés.
    _, counts = index._complete(claude, claude.llm_model, "système", "portion", 100, "extraction")
    assert sent[-1][1]["content"] == "portion" and counts == {"inputTokens": 1000, "outputTokens": 20}


def test_a_failed_consolidation_keeps_the_requirements_found(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, redis = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_single_pass_max_chars": 200})
    storage.put_text("qa/c1/documents/spec/original.md", LONG_SPEC)
    monkeypatch.setattr(qa_extract, "consolidate", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("modèle indisponible")))
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    extraction = storage.get_json("qa/c1/requirements.json")["extraction"]
    assert summary["requirements"] == 8 and extraction["fallback"] == "reduce_failed" and extraction["merged"] == 0


# -- passages : campagne d'avant pgvector ------------------------------------------


def test_a_campaign_without_stored_chunks_is_ingested_again_from_its_texts(campaign):  # noqa: F811
    settings, storage, documents, _ = campaign
    qa.extract_requirements(settings, storage, "c1", documents, "français")
    before = storage.store.count("c1")
    storage.store.rows.clear()  # comme une campagne créée avant pgvector : textes sur S3, rien en base
    for document in documents:
        del storage.objects[document["key"]]  # les originaux ne sont pas relus
    index = qa.open_index(settings, storage, "c1")
    assert len(index.chunks) == before == storage.store.count("c1") and index.mode == "hybride"
    assert {chunk.role for chunk in index.chunks} == {"spec", "context"}
    with pytest.raises(qa_docs.DocumentError, match="aucun document lu"):
        qa.open_index(settings, storage, "inconnue")


# -- lecture des documents ---------------------------------------------------------


class _FakeDocument:
    pages = {1: object(), 2: object()}
    tables = [object()]

    def export_to_markdown(self, image_placeholder=""):
        return "## Règles\n\n| Champ | Règle |\n|---|---|\n| IBAN | Le système refuse un IBAN de moins de 14 caractères. |\n"


def _fake_docling(monkeypatch, fail=None):
    """Faux paquet docling : mêmes noms que le vrai, sans modèle ni torch."""
    created = []

    class Converter:
        def __init__(self, format_options=None, allowed_formats=None):
            created.append(format_options or {"allowed": allowed_formats})

        def convert(self, source):
            if fail:
                raise fail
            return types.SimpleNamespace(document=_FakeDocument())

    modules = {
        "docling": types.ModuleType("docling"),
        "docling.datamodel": types.ModuleType("docling.datamodel"),
        "docling.datamodel.base_models": types.SimpleNamespace(
            InputFormat=types.SimpleNamespace(PDF="pdf", DOCX="docx", PPTX="pptx", HTML="html"), DocumentStream=lambda name, stream: (name, stream.read())
        ),
        "docling.datamodel.pipeline_options": types.SimpleNamespace(
            PdfPipelineOptions=lambda **kw: types.SimpleNamespace(**kw), RapidOcrOptions=lambda **kw: types.SimpleNamespace(**kw)
        ),
        "docling.document_converter": types.SimpleNamespace(
            DocumentConverter=Converter, PdfFormatOption=lambda pipeline_options: pipeline_options
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    qa_docs._docling_converter.cache_clear()
    qa_docs._structure_converter.cache_clear()
    return created


def test_docling_reads_the_document_with_its_tables_and_ocr_settings(monkeypatch):
    created = _fake_docling(monkeypatch)
    monkeypatch.setenv("DOCLING_ARTIFACTS_PATH", "/opt/modeles")
    monkeypatch.setattr(qa_docs, "_pdf_pages", lambda data: (2, 1))
    docling = _settings(qa_pdf_reader="docling")
    text, meta = qa_docs.read_document(docling, "regles.pdf", b"%PDF-faux")
    assert "| IBAN | Le système refuse un IBAN" in text
    pieces = meta.pop("pieces")
    assert meta == {"reader": "docling", "ocr": True, "pages": 2, "tables": 1, "fallback": "", "usage": {}}
    # Le découpage part du Markdown rendu par le lecteur : le tableau reste un tableau sous son titre.
    assert [piece["headings"] for piece in pieces] == [["Règles"]] and "IBAN" in pieces[0]["text"] and pieces[0]["text"].startswith("| Champ")
    options = created[0]["pdf"]
    assert options.do_ocr is True and options.do_table_structure is True and options.artifacts_path == "/opt/modeles"
    assert options.ocr_options.lang == ["latin"]
    # OCR coupé par réglage : Docling lit toujours, sans reconnaissance de caractères.
    qa_docs._docling_converter.cache_clear()
    _, meta = qa_docs.read_document(_settings(qa_pdf_reader="docling", qa_ocr=False), "regles.pdf", b"%PDF-faux")
    assert meta["reader"] == "docling" and meta["ocr"] is False and created[-1]["pdf"].do_ocr is False
    assert qa_docs.ocr_languages(("fr", "en")) == ["latin"] and qa_docs.ocr_languages(("el", "en")) == ["iso:el"]
    qa_docs._docling_converter.cache_clear()


def test_markdown_never_goes_through_docling_and_simple_reading_takes_over(monkeypatch):
    _fake_docling(monkeypatch, fail=RuntimeError("fichier refusé"))
    text, meta = qa_docs.read_document(_settings(), "spec.md", SPEC.encode())
    assert meta["reader"] == "simple" and meta["fallback"] == "" and text.startswith("# Portail client")
    assert meta["pieces"][1]["headings"] == ["Portail client", "Connexion"], "découpé par Docling d'après ses titres"
    html = b"<html><head><style>p{}</style></head><body><h2>Connexion</h2><p>Le mot de passe compte au moins 12 caract&egrave;res.</p><ul><li>Blocage apr&egrave;s 5 &eacute;checs</li></ul></body></html>"
    text, meta = qa_docs.read_document(_settings(), "page.html", html)
    assert meta["reader"] == "simple" and "RuntimeError" in meta["fallback"]
    assert "## Connexion" in text and "au moins 12 caractères" in text and "- Blocage après 5 échecs" in text and "p{}" not in text
    with pytest.raises(qa_docs.DocumentError, match="PowerPoint"):
        qa_docs.read_document(_settings(), "diapos.pptx", b"PK-faux")
    qa_docs._structure_converter.cache_clear()
    # Docling coupé par réglage ou absent du worker : lecture simple, et le suivi dit pourquoi.
    _, meta = qa_docs.read_document(_settings(qa_docling=False), "page.html", html)
    assert meta == {"reader": "simple", "ocr": False, "pages": 0, "tables": 0, "fallback": "", "pieces": [], "usage": {}}
    for name in [name for name in sys.modules if name.startswith("docling")]:
        monkeypatch.setitem(sys.modules, name, None)
    _, meta = qa_docs.read_document(_settings(), "page.html", html)
    assert meta["reader"] == "simple" and "pas installé" in meta["fallback"] and meta["pieces"] == []
    qa_docs._structure_converter.cache_clear()


def test_unreadable_and_oversized_documents_are_refused_clearly(monkeypatch):
    _fake_docling(monkeypatch)
    monkeypatch.setattr(_FakeDocument, "export_to_markdown", lambda self, image_placeholder="": "  \n")
    monkeypatch.setattr(qa_docs, "_pdf_pages", lambda data: (3, 3))
    with pytest.raises(qa_docs.DocumentError, match="pas de texte lisible, même par reconnaissance"):
        qa_docs.read_document(_settings(qa_pdf_reader="docling"), "scan.pdf", b"%PDF-faux")
    with pytest.raises(qa_docs.DocumentError, match="3 pages : la limite est de 2"):
        qa_docs.read_document(_settings(qa_max_pages=2), "scan.pdf", b"%PDF-faux")
    qa_docs._docling_converter.cache_clear()


def test_a_table_is_never_cut_inside_a_row_and_keeps_its_header():
    header = "| Code | Règle |\n|---|---|\n"
    rows = [f"| R{n:03d} | Le système contrôle la valeur numéro {n} avant d'accepter la demande. |" for n in range(60)]
    section = qa_docs.DocSection(id="t", index=0, title="Table des règles", text="Introduction.\n\n" + header + "\n".join(rows))
    chunks = qa_docs.chunk_section("d", "regles.pdf", "spec", section)
    tables = [chunk.text for chunk in chunks if "| R" in chunk.text]
    assert len(tables) > 2 and all(len(text) <= qa_docs.CHUNK_CHARS * 1.5 for text in tables)
    found = []
    for text in tables:
        lines = [line for line in text.splitlines() if line.startswith("|")]
        assert lines[0] == "| Code | Règle |" and lines[1] == "|---|---|", "l'en-tête est répété dans chaque morceau"
        assert all(line.endswith("|") for line in lines), "aucune ligne coupée"
        found += lines[2:]
    assert found == rows


# -- lectures répétées ----------------------------------------------------------------


TEXT = (
    "Le mot de passe compte au moins 12 caractères. Après 5 échecs en 15 minutes, le compte est bloqué. "
    "La session expire après 120 minutes d'inactivité."
)


def _cited(statement, quote, section="s1"):
    item = _req(statement, section)
    item["source"] = {**item["source"], "quote": quote}
    return item


def _sections():
    return {
        "s1": qa_docs.DocSection(id="s1", index=0, title="Connexion", text=TEXT),
        "s2": qa_docs.DocSection(id="s2", index=1, title="Virements", text="Un virement est plafonné à 3 000 euros par jour."),
    }


def test_a_later_reading_only_adds_what_cites_another_place_of_the_text():
    first = [
        _cited("Le mot de passe a 12 caractères au moins.", "Le mot de passe compte au moins 12 caractères"),
        _cited("Un virement est plafonné à 3 000 euros par jour.", "Un virement est plafonné à 3 000 euros", "s2"),
    ]
    later = [
        # Même phrase du document, autres mots : la première lecture l'emporte.
        _cited("Douze caractères minimum pour le mot de passe.", "mot de passe compte au moins 12 caractères."),
        # Extrait introuvable dans le texte : rien ne prouve que le document le dit.
        _cited("Le compte est supprimé après un an.", "le compte est supprimé après un an"),
        _cited("Exigence sans extrait.", ""),
        # Énoncé déjà gardé, appuyé sur une autre phrase.
        _cited("Un virement est plafonné à 3 000 euros par jour.", "La session expire après 120 minutes"),
        # Deux règles que la première lecture avait manquées, dans le désordre.
        _cited("La session expire après 120 minutes d'inactivité.", "La session expire après 120 minutes d'inactivité"),
        _cited("Le compte est bloqué après 5 échecs en 15 minutes.", "Après 5 échecs en 15 minutes, le compte est bloqué"),
    ]
    merged, added = qa_extract.merge_passes(first, later, _sections())
    assert added == 2
    assert [item["statement"] for item in merged] == [
        "Le mot de passe a 12 caractères au moins.",
        "Le compte est bloqué après 5 échecs en 15 minutes.",
        "La session expire après 120 minutes d'inactivité.",
        "Un virement est plafonné à 3 000 euros par jour.",
    ], "les exigences retrouvées prennent leur place dans l'ordre du document"
    assert merged[0] is first[0] and first == first[:2], "la première lecture n'est pas modifiée"
    assert qa_extract.merge_passes(first, first, _sections()) == (first, 0)
    assert qa_extract.quote_span(later[1], _sections()) is None and qa_extract.quote_span(first[1], _sections())[0] == "s2"


def test_a_failed_later_reading_keeps_what_the_first_one_found():
    notes = []

    def read(note):
        notes.append(note)
        if len(notes) == 2:
            raise qa_extract.ModelOutputError("réponse illisible")
        quote = "Le mot de passe compte au moins 12" if len(notes) == 1 else "La session expire après 120 minutes"
        return [_cited(f"Règle de la lecture {len(notes)}.", quote)], {"inputTokens": 10}

    items, usage, added = qa_extract.read_passes(read, 3, _sections())
    assert notes[0] == "" and notes[1] == qa_extract.PASS_NOTE.format(n=2) and notes[2] == qa_extract.PASS_NOTE.format(n=3)
    assert [item["statement"] for item in items] == ["Règle de la lecture 1.", "Règle de la lecture 3."] and added == 1
    assert usage == {"inputTokens": 20}
    # La première lecture, elle, fait échouer la partie : l'appelant décide (redécoupage, autre mode).
    with pytest.raises(qa_extract.TruncatedAnswer):
        qa_extract.read_passes(lambda note: (_ for _ in ()).throw(qa_extract.TruncatedAnswer("coupée")), 2, _sections())


def test_every_part_is_read_twice_by_default_and_recovered_requirements_are_counted(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_extract_passes": 2})
    real = qa_extract._complete
    notes = []

    def spy(*args, **kwargs):
        if args[5] == "extraction des exigences":
            notes.append("Lecture indépendante n° 2" in args[3])
        return real(*args, **kwargs)

    monkeypatch.setattr(qa_extract, "_complete", spy)
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    data = storage.get_json("qa/c1/requirements.json")
    extraction = data["extraction"]
    assert notes == [False, True], "un document court : deux lectures, deux appels"
    # Le faux modèle retrouve à la relecture une règle de plus dans chaque section assez longue.
    assert extraction["mode"] == "single_pass" and extraction["passes"] == 2 and extraction["recovered"] == 2
    recovered = [r for r in data["requirements"] if "règle simulée 3" in r["statement"]]
    assert len(recovered) == 2 and all(r["source"]["quote_found"] for r in recovered)
    assert summary["requirements"] == 8 and [r["id"] for r in data["requirements"]] == [f"EX-{n:03d}" for n in range(1, 9)]
    sections = [r["source"]["section_id"] for r in data["requirements"]]
    assert sections == sorted(sections, key=["connexion", "virements", "historique"].index), "ordre du document gardé"
    # Rejouée, la tâche ne relit rien et retrouve son décompte.
    qa.extract_requirements(settings, storage, "c1", documents[:1], "français", attempt=1)
    assert len(notes) == 2 and storage.get_json("qa/c1/requirements.json")["extraction"]["recovered"] == 2


def test_parts_of_a_long_specification_are_read_twice_and_a_single_reading_changes_the_cache_key(campaign, monkeypatch):  # noqa: F811
    settings, storage, documents, _ = campaign
    twice = type(settings)(**{**settings.__dict__, "qa_single_pass_max_chars": 200, "qa_extract_passes": 2})
    storage.put_text("qa/c1/documents/spec/original.md", LONG_SPEC)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (300,))
    real = qa_extract._complete
    calls = []
    monkeypatch.setattr(qa_extract, "_complete", lambda *a, **k: (calls.append(a[5]), real(*a, **k))[1])
    qa.extract_requirements(twice, storage, "c1", documents[:1], "français")
    extraction = storage.get_json("qa/c1/requirements.json")["extraction"]
    assert extraction["mode"] == "in_context" and extraction["rechecked"] == 0
    assert calls.count("extraction des exigences") == 2 * extraction["groups"]
    assert extraction["recovered"] >= 1 and extraction["candidates"] > 8
    # Une seule lecture demandée ensuite : les parties sont relues, pas reprises du résultat à deux lectures.
    calls.clear()
    once = type(settings)(**{**twice.__dict__, "qa_extract_passes": 1})
    qa.extract_requirements(once, storage, "c1", documents[:1], "français")
    assert calls.count("extraction des exigences") == extraction["groups"]
    assert storage.get_json("qa/c1/requirements.json")["extraction"]["recovered"] == 0
