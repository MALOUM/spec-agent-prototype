"""Agent QA : documents, recherche, Gherkin, puis les deux étapes de bout en bout sur le faux modèle."""

import importlib.util
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import fakeredis
import numpy as np
import pytest

from qa_memory_store import MemoryChunkStore
from spec_agent import live, qa, qa_docs, qa_extract, qa_gherkin, qa_rag, qa_store
from spec_agent.config import load_settings

ROOT = Path(__file__).resolve().parents[1]

SPEC = """# Portail client

Document de spécification du portail.

## Connexion

L'utilisateur se connecte avec son adresse électronique et son mot de passe. Le mot de passe compte
au moins 12 caractères. Après 5 échecs en 15 minutes, le compte est bloqué pendant 15 minutes.

### Session

La session expire après 120 minutes d'inactivité.

## Virements

Un virement est plafonné à 3 000 euros par jour. Au-delà, la demande est refusée avec le message
« Plafond dépassé ».

## Historique

Ce chapitre retrace l'histoire du projet.
"""

CONTEXT = """# Politique de sécurité

## Mots de passe

Le mot de passe doit contenir une majuscule, un chiffre et un caractère spécial. Le blocage du compte
après échecs est levé par un administrateur ou automatiquement après 15 minutes.

## Plafonds

Le plafond de virement des comptes professionnels est de 10 000 euros par jour.
"""


class MemoryStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def ensure_bucket(self):
        pass

    def put_bytes(self, key, data, content_type=""):
        self.objects[key] = data

    def put_text(self, key, text, content_type=""):
        self.objects[key] = text.encode()

    def put_json(self, key, obj):
        self.objects[key] = json.dumps(obj, ensure_ascii=False).encode()

    def get_bytes(self, key):
        return self.objects[key]

    def get_text(self, key):
        return self.objects[key].decode()

    def get_json(self, key):
        return json.loads(self.objects[key])

    def exists(self, key):
        return key in self.objects

    def list_keys(self, prefix):
        return [key for key in self.objects if key.startswith(prefix)]


def _settings(**changes):
    settings = load_settings()
    return type(settings)(**{**settings.__dict__, **changes})


# -- documents ------------------------------------------------------------------


def test_sections_follow_the_main_heading_level_and_skip_code_fences():
    sections = qa_docs.split_sections(SPEC + "\n## Annexe\n```\n## pas un titre\n```\n")
    assert [s.id for s in sections] == ["connexion", "virements", "historique", "annexe"]
    assert "### Session" in sections[0].text and "## pas un titre" in sections[3].text


def test_document_without_headings_is_cut_by_size():
    text = "\n\n".join(f"Paragraphe {n} " + "mot " * 300 for n in range(12))
    sections = qa_docs.split_sections(text)
    assert len(sections) > 1 and sections[0].title == "Partie 1"
    assert all(len(s.text) <= qa_docs.FALLBACK_SECTION_CHARS for s in sections)


def test_chunks_keep_their_heading_path():
    sections = qa_docs.split_sections(SPEC)
    chunks = qa_docs.chunk_document("d1", "spec.md", "spec", sections)
    long_section = qa_docs.DocSection("s", 0, "Règles", "### Détail\n\n" + "phrase utile. " * 200)
    pieces = qa_docs.chunk_section("d1", "spec.md", "spec", long_section)
    assert len(pieces) > 1 and all(p.path == "Règles > Détail" and len(p.text) <= qa_docs.CHUNK_CHARS for p in pieces)
    assert chunks[0].searchable.startswith("spec.md > Connexion\n")
    assert len({c.id for c in chunks}) == len(chunks)


def test_unreadable_documents_are_refused_with_a_clear_message():
    with pytest.raises(qa_docs.DocumentError, match="vide"):
        qa_docs.to_markdown("vide.md", b"  \n")
    with pytest.raises(qa_docs.DocumentError, match="Format non pris en charge"):
        qa_docs.to_markdown("tableau.xlsx", b"x" * 100)
    with pytest.raises(qa_docs.DocumentError, match="PDF illisible"):
        qa_docs.to_markdown("faux.pdf", b"pas un pdf" * 10)


def test_docx_headings_and_tables_become_markdown(tmp_path):
    import docx

    document = docx.Document()
    document.add_heading("Paiement", level=1)
    document.add_paragraph("Le paiement est refusé au-delà de 500 euros.")
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Carte", "Plafond"
    table.rows[1].cells[0].text, table.rows[1].cells[1].text = "Bleue", "500"
    path = tmp_path / "spec.docx"
    document.save(path)
    markdown = qa_docs.to_markdown("spec.docx", path.read_bytes())
    assert "# Paiement" in markdown and "| Carte | Plafond |" in markdown and "| Bleue | 500 |" in markdown


# -- recherche ------------------------------------------------------------------


def _index(with_vectors=False):
    spec = qa_docs.chunk_document("spec", "spec.md", "spec", qa_docs.split_sections(SPEC))
    context = qa_docs.chunk_document("ctx", "securite.md", "context", qa_docs.split_sections(CONTEXT))
    store = MemoryChunkStore()
    for chunks in (spec, context):
        vectors = None
        if with_vectors:
            vectors = [[1.0, 0.0, 0.0, 0.0] for _ in chunks]
            if chunks is context:
                vectors[-1] = [0.0, 1.0, 0.0, 0.0]  # seul le dernier passage (plafonds pro) ressemble à la requête
        store.replace_document("c1", chunks[0].doc_id, chunks, [qa_rag.search_text(c) for c in chunks], vectors, "m")
    return qa_rag.RagIndex(campaign_id="c1", chunks=spec + context, store=store, embedding_model="m" if with_vectors else "")


def test_word_search_ranks_the_passage_with_the_query_terms_first():
    index = _index()
    best = index.search(None, ["virement plafonné, demande refusée"])[0][0]
    assert "plafonné à 3 000 euros" in index.chunks[best].text
    only_context = index.search(None, ["plafond virement euros"], roles=("context",))
    assert index.chunks[only_context[0][0]].filename == "securite.md"
    assert index.has(("context",)) and not index.has(("autre",))
    assert qa_rag.tokenize("L'été à Zürich, c'est d'accord") == ["ete", "zurich", "accord"]
    assert qa_rag.search_text(index.chunks[best]).startswith("spec md virements")


def test_rrf_rewards_agreement_between_rankings():
    fused = qa_rag.rrf([[1, 2, 3], [2, 1, 4], [2, 5]])
    assert [item for item, _ in fused][:2] == [2, 1]


def test_hybrid_search_adds_the_vector_ranking():
    index = _index(with_vectors=True)
    query = np.array([[0.0, 1.0, 0.0, 0.0]], dtype=np.float32)
    lexical = [position for position, _ in _index().search(None, ["blocage du compte"])]
    hybrid = [position for position, _ in index.search(None, ["blocage du compte"], query_vectors=query)]
    last = len(index.chunks) - 1
    assert index.mode == "hybride" and last in hybrid and last not in lexical


def test_chunks_go_to_the_store_and_embeddings_are_reused(monkeypatch):
    settings = _settings(embedding_model="openai/embed")
    calls = []

    def fake_embed(_settings, texts):
        calls.append(len(texts))
        return np.ones((len(texts), 3), dtype=np.float32)

    monkeypatch.setattr(qa_rag, "embed_texts", fake_embed)
    store = MemoryChunkStore()
    chunks = _index().chunks
    spec = [chunk for chunk in chunks if chunk.doc_id == "spec"]
    built = qa_rag.build_index(settings, store, "c1", spec)
    assert built.mode == "hybride" and calls == [len(spec)] and store.writes == ["spec"]
    qa_rag.build_index(settings, store, "c1", chunks)
    assert calls == [len(spec), len(chunks) - len(spec)], "seul le nouveau document est calculé"
    assert store.writes == ["spec", "ctx"], "le document inchangé n'est pas réécrit"
    loaded = qa_rag.load_index(settings, store, "c1")
    assert loaded.mode == "hybride" and len(loaded.chunks) == len(chunks)
    # Autre modèle d'embeddings : les vecteurs en base ne servent plus, tout est recalculé.
    other = _settings(embedding_model="openai/autre")
    assert qa_rag.load_index(other, store, "c1").mode == "lexicale"
    qa_rag.build_index(other, store, "c1", chunks)
    assert calls[-1] == len(chunks) and qa_rag.load_index(other, store, "c1").mode == "hybride"
    # Un document retiré de la campagne quitte la base, et une autre campagne ne voit rien.
    qa_rag.build_index(other, store, "c1", spec)
    assert store.count("c1") == len(spec) and store.count("c2") == 0


def test_search_stays_lexical_when_embeddings_fail(monkeypatch):
    settings = _settings(embedding_model="openai/embed")
    monkeypatch.setattr(qa_rag, "embed_texts", lambda *_: (_ for _ in ()).throw(RuntimeError("clé refusée")))
    store = MemoryChunkStore()
    index = qa_rag.build_index(settings, store, "c1", _index().chunks)
    assert index.mode == "lexicale" and "clé refusée" in index.embedding_error
    assert store.count("c1") == len(index.chunks) and index.search(settings, ["virement plafonné"])


def test_rerank_keeps_useful_passages_and_survives_a_bad_answer(monkeypatch):
    index = _index()
    requirement = {"id": "EX-001", "title": "Plafond", "statement": "Le virement est plafonné."}
    answers = iter(['{"passages": [{"n": 0, "note": 1}, {"n": 1, "note": 3}, {"n": 2, "note": 2}]}', "pas du JSON"])
    monkeypatch.setattr(qa_rag, "_complete", lambda *a, **k: (next(answers), {"inputTokens": 1}))
    assert qa_rag.rerank(load_settings(), requirement, index, [0, 1, 2], 8, {}) == [1, 2]
    assert qa_rag.rerank(load_settings(), requirement, index, [0, 1, 2], 2, {}) == [0, 1]


# -- Gherkin --------------------------------------------------------------------

FEATURE = """```gherkin
Feature: EX-001 - Connexion

  @C1 @P1 @nominal
  Scenario: Connexion réussie
    Given un compte actif "a@exemple.fr"
    When il se connecte avec le bon mot de passe
    Then le tableau de bord s'affiche

  @C2 @limite
  Scenario Outline: Longueur du mot de passe
    Given un mot de passe de <n> caractères
    When il est saisi
    Then la réponse est "<r>"
    Examples:
      | n | r |
      | 11 | refus |

  @C3
  Scenario: Incomplet
    Given rien d'autre
```"""


def test_feature_is_parsed_and_rewritten_canonically():
    feature = qa_gherkin.parse_feature(FEATURE)
    assert feature.name == "EX-001 - Connexion" and [s.name for s in feature.scenarios][0] == "Connexion réussie"
    outline = feature.scenarios[1]
    assert outline.outline and "    | n  | r     |\n    | 11 | refus |" in outline.gherkin
    assert feature.scenarios[2].problems and not feature.scenarios[0].problems


def test_scenarios_split_service_tags_from_jira_tags():
    feature = qa_gherkin.parse_feature(FEATURE)
    scenarios = qa.scenarios_from(feature, "EX-001", {"C1", "C2"}, {"P1"})
    first = scenarios[0]
    assert first["id"] == "EX-001-T01" and first["coverage"] == ["C1"] and first["sources"] == ["P1"]
    assert first["tags"] == ["@nominal"] and first["gherkin"].startswith("@nominal\nScenario: Connexion réussie")
    assert scenarios[2]["coverage"] == [] and scenarios[2]["gherkin"].startswith("Scenario: Incomplet")
    points = [{"id": "C1"}, {"id": "C2"}, {"id": "C3"}]
    assert qa.coverage_of(points, scenarios) == {"total": 3, "covered": 2, "missing": ["C3"]}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "vide"),
        ("Scenario: t\n  Given a", "il manque une étape When"),
        ("du texte libre", "exactement un scénario"),
        ("Scenario: t\n  Given a\n  Whenn b\n  Then c", "n'est pas attendu ici"),
        ("Feature: x\nScenario: t\n  Given a\n  When b\n  Then c", "un seul scénario"),
        ("Scenario Outline: t\n  Given <a>\n  When b\n  Then c", "tableau Examples"),
    ],
)
def test_hand_written_scenario_is_refused_with_its_reason(text, reason):
    with pytest.raises(qa_gherkin.GherkinError, match=reason):
        qa_gherkin.parse_scenario(text)


def test_feature_file_reassembles_scenarios():
    scenario = qa_gherkin.parse_scenario("@nominal\nScenario: t\n Given a\n When b\n Then c")
    text = qa_gherkin.feature_file("EX-001 - T", "Le système…", ["@EX-001"], "Given un contexte", [scenario.gherkin])
    assert text.startswith("@EX-001\nFeature: EX-001 - T\n  Le système…\n\n  Background:\n    Given un contexte\n\n  @nominal\n")
    assert [s.name for s in qa_gherkin.parse_feature(text).scenarios] == ["t"]


def test_gherkin_module_is_identical_in_the_api():
    """L'API valide les scénarios modifiés à la main avec la même grammaire, sans importer le worker."""
    worker = (ROOT / "src" / "spec_agent" / "qa_gherkin.py").read_text(encoding="utf-8")
    api = (ROOT / "backend" / "src" / "spec_api" / "domain" / "gherkin.py").read_text(encoding="utf-8")
    assert worker == api


# -- les deux étapes, sur le faux modèle -------------------------------------------


@pytest.fixture(scope="module")
def mock_llm():
    spec = importlib.util.spec_from_file_location("mock_llm_server", ROOT / "mock_llm" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.STREAM_DELAY = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


@pytest.fixture
def campaign(mock_llm, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "openai/mock")
    monkeypatch.setenv("LLM_MODEL_INDEX", "openai/mock")
    monkeypatch.setenv("LLM_API_BASE", mock_llm)
    monkeypatch.setenv("LLM_API_KEY", "mock")
    monkeypatch.setenv("EMBEDDING_MODEL", "openai/mock-embed")
    monkeypatch.setenv("PROMPT_CACHE", "false")
    # Une lecture par partie et pas de phrase de contexte : ces tests comptent les appels au modèle.
    # Les lectures répétées et les phrases de contexte ont leurs tests dans `test_qa_extract.py`
    # et `test_qa_ingest.py`, avec les réglages par défaut.
    monkeypatch.setenv("QA_EXTRACT_PASSES", "1")
    monkeypatch.setenv("QA_CHUNK_CONTEXT", "false")
    storage = MemoryStorage()
    storage.put_text("qa/c1/documents/spec/original.md", SPEC)
    storage.put_text("qa/c1/documents/ctx/original.md", CONTEXT)
    documents = [
        {"id": "spec", "key": "qa/c1/documents/spec/original.md", "filename": "spec.md", "role": "spec"},
        {"id": "ctx", "key": "qa/c1/documents/ctx/original.md", "filename": "securite.md", "role": "context"},
    ]
    redis = fakeredis.FakeRedis(decode_responses=True)
    live.configure("redis://test", redis)
    store = MemoryChunkStore()
    storage.store = store
    monkeypatch.setattr(qa_store, "open_store", lambda _settings: store)
    yield load_settings(), storage, documents, redis
    live.configure("")


def _events(redis):
    return [json.loads(fields["e"]) for _, fields in redis.xrange(live.stream_key("c1"))]


def test_step_one_extracts_numbered_requirements_with_their_source(campaign):
    settings, storage, documents, redis = campaign
    summary = qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    data = storage.get_json("qa/c1/requirements.json")
    ids = [r["id"] for r in data["requirements"]]
    assert summary["requirements"] == len(ids) == 6 and ids[0] == "EX-001" and ids[-1] == "EX-006"
    first = data["requirements"][0]
    assert first["source"]["section_id"] == "connexion" and first["source"]["quote_found"] is True
    assert first["type"] == "fonctionnelle" and first["criteria"] == ["Critère simulé."] and first["refined"] is False
    kinds = [event["kind"] for event in _events(redis)]
    assert kinds[0] == "scope_start" and kinds[-1] == "scope_end" and "status" in kinds
    ingest = storage.get_json("qa/c1/ingest.json")
    assert ingest["mode"] == "hybride" and ingest["chunks"] == storage.store.count("c1") > 0
    assert ingest["readers"] == {"spec.md": "simple"} and ingest["ocr_documents"] == []
    assert summary["extraction_mode"] == "single_pass" and data["extraction"]["mode"] == "single_pass"
    assert summary["chunks"] == ingest["chunks"] and summary["search_mode"] == "hybride"


def test_context_documents_refine_requirements_and_keep_the_original(campaign):
    settings, storage, documents, _ = campaign
    qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    before = storage.get_json("qa/c1/requirements.json")["requirements"]
    summary = qa.refine_requirements(settings, storage, "c1", documents, "")
    after = storage.get_json("qa/c1/requirements.json")
    refined = [r for r in after["requirements"] if r["refined"]]
    assert summary["refined"] == len(refined) >= 1 and after["version"] == 2
    one = refined[0]
    original = next(r for r in before if r["id"] == one["id"])
    assert one["refinement"]["original"]["statement"] == original["statement"] != one["statement"]
    assert one["refinement"]["sources"][0]["filename"] == "securite.md"
    assert [r["id"] for r in after["requirements"]] == [r["id"] for r in before]


def test_refining_without_context_document_is_refused(campaign):
    settings, storage, documents, _ = campaign
    qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    with pytest.raises(qa_docs.DocumentError, match="Aucun document de contexte"):
        qa.refine_requirements(settings, storage, "c1", documents[:1], "")


def test_step_two_writes_tests_until_every_point_is_covered(campaign):
    settings, storage, documents, redis = campaign
    qa.extract_requirements(settings, storage, "c1", documents, "français")
    result = qa.generate_tests(settings, storage, "c1", ["EX-003", "EX-001"], "français", "Insister sur les limites.")
    assert [item["requirement_id"] for item in result["requirements"]] == ["EX-003", "EX-001"]
    tests = storage.get_json("qa/c1/tests/EX-003.json")
    # Le faux modèle oublie C3 au premier passage : le contrôle le fait ajouter.
    assert tests["coverage"] == {"total": 3, "covered": 3, "missing": []} and tests["corrections"] == 1
    assert [s["id"] for s in tests["scenarios"]] == ["EX-003-T01", "EX-003-T02", "EX-003-T03"]
    assert tests["scenarios"][1]["outline"] and tests["scenarios"][2]["hypothesis"]
    assert all(s["gherkin"].splitlines()[0].startswith("@") and "@C" not in s["gherkin"] for s in tests["scenarios"])
    assert tests["passages"] and tests["scenarios"][0]["sources"] == ["P1"]
    assert tests["retrieval"]["mode"] == "hybride" and len(tests["retrieval"]["queries"]) == 3
    assert tests["version"] == 1 and tests["hypotheses"]
    for scenario in tests["scenarios"]:
        qa_gherkin.parse_scenario(scenario["gherkin"])
    scopes = {event["scope"] for event in _events(redis)}
    assert {"EX-001", "EX-003"} <= scopes
    again = qa.generate_tests(settings, storage, "c1", ["EX-003"], "", "")
    assert again["scenarios"] == 3 and storage.get_json("qa/c1/tests/EX-003.json")["version"] == 2


def test_unknown_requirement_is_refused(campaign):
    settings, storage, documents, _ = campaign
    qa.extract_requirements(settings, storage, "c1", documents[:1], "français")
    with pytest.raises(KeyError, match="EX-999"):
        qa.generate_tests(settings, storage, "c1", ["EX-999"], "", "")


# -- spécification longue : réponses coupées, reprises ---------------------------------


def test_long_sections_are_split_at_paragraphs_and_keep_their_identity():
    paragraphs = [f"Règle {n} : " + "le système vérifie la valeur. " * 20 for n in range(40)]
    section = qa_docs.DocSection(id="s2", index=2, title="Architecture", text="\n\n".join(paragraphs))
    small = qa_docs.DocSection(id="s3", index=3, title="Annexe", text="Courte annexe.")
    groups = qa.group_sections([section, small])
    assert len(groups) > 2 and all(sum(len(part.text) for part in group) <= qa.EXTRACT_GROUP_CHARS for group in groups)
    parts = [part for group in groups for part in group if part.id == "s2"]
    assert {part.title for part in parts} == {"Architecture"}
    assert "".join(part.text for part in parts).split() == section.text.split()
    assert all(part.text.lstrip().startswith("Règle") for part in parts)
    assert qa.split_text("x" * 5000, 2000) == ["x" * 2000, "x" * 2000, "x" * 1000]


def _answer(count: int, section: str = "s1") -> str:
    items = [{"titre": f"T{n}", "enonce": f"Énoncé {section} {n}", "section": section, "extrait": "valeur"} for n in range(count)]
    return json.dumps({"exigences": items})


def test_a_truncated_answer_splits_the_text_instead_of_asking_again(monkeypatch):
    settings = load_settings()
    limit = max(settings.llm_max_tokens, 8000)
    text = "\n\n".join(f"Paragraphe {n} : la valeur est contrôlée. " * 12 for n in range(12))
    section = qa_docs.DocSection(id="s1", index=1, title="Architecture", text=text)
    calls: list[int] = []

    def fake(_settings, _model, _system, user, max_tokens, *_):
        size = len(user)
        calls.append(size)
        assert max_tokens == limit
        if size > 3000:  # réponse coupée par la limite de sortie : JSON incomplet
            return _answer(3)[:-20], {"inputTokens": 10, "outputTokens": limit}
        return _answer(2, f"s1-{len(calls)}"), {"inputTokens": 10, "outputTokens": 50}

    monkeypatch.setattr(qa_extract, "_complete", fake)
    document = {"id": "d1", "filename": "spec.md"}
    found, usage = qa._extract_group(settings, document, ["Architecture"], [section], "français", {"s1": section})
    assert len(calls) >= 3 and calls[0] > 3000, "le texte doit être redécoupé, pas redemandé tel quel"
    assert calls.count(calls[0]) == 1
    assert len(found) == 2 * (len(calls) - sum(1 for size in calls if size > 3000))
    assert all(item["source"]["section_id"] == "s1" and item["source"]["quote_found"] for item in found)
    assert usage["inputTokens"] == 10 * len(calls)


def test_an_unreadable_answer_that_cannot_be_split_is_not_retried_forever(monkeypatch):
    settings = load_settings()
    section = qa_docs.DocSection(id="s1", index=1, title="Courte", text="Une règle.")
    calls = []
    monkeypatch.setattr(qa_extract, "_complete", lambda *a: (calls.append(1), ("pas du JSON", {"outputTokens": 5}))[1])
    with pytest.raises(qa.ModelOutputError, match="Courte"):
        qa._extract_group(settings, {"id": "d1", "filename": "spec.md"}, [], [section], "français")
    assert len(calls) == 2


def test_groups_already_read_are_kept_when_the_task_is_replayed(campaign, monkeypatch):
    settings, storage, documents, _ = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_single_pass_max_chars": 100})  # lecture par parties
    documents = documents[:1]
    real = qa._extract_group
    calls: list[str] = []

    def flaky(settings, document, outline, group, language, sections=None, **more):
        calls.append(group[0].title)
        if group[0].title == "Virements" and calls.count("Virements") == 1:
            raise RuntimeError("panne passagère")
        return real(settings, document, outline, group, language, sections, **more)

    monkeypatch.setattr(qa, "_extract_group", flaky)
    monkeypatch.setattr(qa.group_sections, "__defaults__", (150,))
    with pytest.raises(RuntimeError, match="panne"):
        qa.extract_requirements(settings, storage, "c1", documents, "français")
    first = len(calls)
    summary = qa.extract_requirements(settings, storage, "c1", documents, "français", attempt=1)
    assert summary["requirements"] > 0
    assert len(calls) - first < first, "les groupes déjà lus ne sont pas redemandés"
    assert calls[first:].count("Virements") >= 1
