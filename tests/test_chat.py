"""Chat d'affinage : historique, outils sur la spécification, tour complet avec un agent simulé."""

import json

import fakeredis
import pytest

from spec_agent import chat, live, pipeline
from spec_agent.config import load_settings
from spec_agent.repo import RepoExplorer
from spec_agent.storage import run_prefix

RUN = "run-1"


class MemoryStorage:
    def __init__(self):
        self.objects: dict[str, str] = {}

    def put_text(self, key, text, content_type=""):
        self.objects[key] = text

    def put_json(self, key, obj):
        self.objects[key] = json.dumps(obj)

    def get_text(self, key):
        return self.objects[key]

    def get_json(self, key):
        return json.loads(self.objects[key])

    def exists(self, key):
        return key in self.objects


@pytest.fixture
def run(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("def main():\n    return 42\n", encoding="utf-8")
    explorer = RepoExplorer(tmp_path)
    monkeypatch.setattr(pipeline, "local_repo", lambda *args: explorer)
    storage = MemoryStorage()
    prefix = run_prefix(RUN)
    sections = [{"id": "archi", "title": "Architecture"}, {"id": "tests", "title": "Tests"}]
    storage.put_json(
        f"{prefix}/plan.json",
        {
            "source": {"repo": "demo", "zip_key": "z", "commit_sha": "abc"},
            "overview": {"file_count": 1, "tree": "app.py"},
            "language": "français",
            "sections": [{**s, "instructions": "", "static_text": ""} for s in sections],
            "preamble": "# Spec",
        },
    )
    for section in sections:
        storage.put_text(f"{prefix}/sections/{section['id']}.md", f"Le port est 8000 [app.py:L1-L2]. Section {section['id']}.")
        storage.put_json(
            f"{prefix}/sections/{section['id']}.json",
            {"section_id": section["id"], "title": section["title"], "version": 1, "usage": {}, "tool_calls": 0, "checks": {}},
        )
    return storage


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    return load_settings()


def spec_tools(settings, storage, request="corrige le port"):
    plan = storage.get_json(f"{run_prefix(RUN)}/plan.json")
    tools = chat.SpecTools(settings, storage, RUN, plan, request)
    return tools, {t.tool_name: t for t in tools.build()}


def test_replay_ne_garde_que_les_tours_termines():
    messages = [
        {"turn_id": "t1", "role": "user", "text": "Où est le port ?"},
        {"turn_id": "t1", "role": "assistant", "text": "Dans app.py.", "changed_sections": [{"id": "archi"}]},
        {"turn_id": "t2", "role": "user", "text": "Et les tests ?"},
        {"turn_id": "t2", "role": "assistant", "text": "", "status": "failed"},
        {"turn_id": "t3", "role": "user", "text": "sans réponse"},
    ]
    replayed = chat.replay(messages)
    assert [m["role"] for m in replayed] == ["user", "assistant"]
    assert replayed[0]["content"][0]["text"] == "Où est le port ?"
    assert "archi" in replayed[1]["content"][0]["text"]


def test_lecture_et_recherche_dans_la_spec(settings, run):
    _, tools = spec_tools(settings, run)
    text = tools["read_sections"](section_ids=["archi", "inconnue"])
    assert '<section id="archi" titre="Architecture">' in text and "section inconnue" in text
    assert "Section tests" in tools["read_sections"](section_ids=[])
    hits = tools["search_spec"](pattern="port est \\d+")
    assert hits.splitlines() == [
        "archi:1: Le port est 8000 [app.py:L1-L2]. Section archi.",
        "tests:1: Le port est 8000 [app.py:L1-L2]. Section tests.",
    ]
    assert tools["search_spec"](pattern="(").startswith("Erreur")
    assert "Aucune occurrence" in tools["search_spec"](pattern="introuvable")


def test_edit_section_versionne_et_refuse_l_ambigu(settings, run):
    state, tools = spec_tools(settings, run)
    result = tools["edit_section"](section_id="archi", old_text="8000", new_text="8080")
    assert "version 2" in result and "1 citations" in result
    prefix = run_prefix(RUN)
    assert "8080" in run.get_text(f"{prefix}/sections/archi.md")
    assert "8000" in run.get_text(f"{prefix}/sections/history/archi.v1.md")
    meta = run.get_json(f"{prefix}/sections/archi.json")
    assert meta["version"] == 2 and meta["feedback"] == "corrige le port" and meta["checks"]["citations"] == 1
    assert state.changed["archi"] == {"id": "archi", "title": "Architecture", "version": 2, "how": "edit"}

    assert "introuvable" in tools["edit_section"](section_id="archi", old_text="absent", new_text="x")
    assert "section inconnue" in tools["edit_section"](section_id="nope", old_text="a", new_text="b")
    run.put_text(f"{prefix}/sections/tests.md", "a a")
    assert "2 fois" in tools["edit_section"](section_id="tests", old_text="a", new_text="b")
    assert list(state.changed) == ["archi"]


def test_rewrite_section_delegue_au_redacteur(settings, run, monkeypatch):
    calls = []

    def fake_write(settings, storage, run_id, section_id, feedback=""):
        calls.append((run_id, section_id, feedback))
        if section_id == "tests":
            raise RuntimeError("modèle indisponible")
        return {"version": 3, "checks": {"citations": 4, "invalid_citations": ["x.py:L1"], "mermaid_issues": []}}

    monkeypatch.setattr(pipeline, "write_section", fake_write)
    state, tools = spec_tools(settings, run)
    result = tools["rewrite_section"](section_id="archi", instructions="Détaille le démarrage, voir app.py L1-L2.")
    assert "version 3" in result and "1 invalides" in result
    assert calls == [(RUN, "archi", "Détaille le démarrage, voir app.py L1-L2.")]
    assert state.changed["archi"]["how"] == "rewrite"
    assert "consignes" in tools["rewrite_section"](section_id="archi", instructions=" ")
    assert "échoué" in tools["rewrite_section"](section_id="tests", instructions="x")
    assert list(state.changed) == ["archi"]


def test_le_nombre_de_sections_modifiees_par_tour_est_borne(settings, run, monkeypatch):
    monkeypatch.setattr(chat, "MAX_SECTION_CHANGES", 1)
    _, tools = spec_tools(settings, run)
    assert "version 2" in tools["edit_section"](section_id="archi", old_text="8000", new_text="8080")
    assert "déjà modifiées" in tools["edit_section"](section_id="tests", old_text="8000", new_text="8080")
    assert "version 3" in tools["edit_section"](section_id="archi", old_text="8080", new_text="9090")


def test_actions_relues_dans_la_conversation():
    messages = [
        {"role": "assistant", "content": [{"text": "Je cherche."}, {"toolUse": {"toolUseId": "1", "name": "search_code", "input": {"pattern": "port"}}}]},
        {"role": "user", "content": [{"toolResult": {"toolUseId": "1", "status": "success", "content": [{"text": "app.py:1"}]}}]},
        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "2", "name": "read_file", "input": {"path": "x"}}}]},
        {"role": "user", "content": [{"toolResult": {"toolUseId": "2", "status": "success", "content": [{"text": "Erreur : absent"}]}}]},
    ]
    assert chat._actions(messages) == [
        {"name": "search_code", "input": {"pattern": "port"}, "ok": True},
        {"name": "read_file", "input": {"path": "x"}, "ok": False},
    ]


@pytest.fixture
def feed():
    client = fakeredis.FakeRedis(decode_responses=True)
    live.configure("redis://test", client)
    yield client
    live.configure("")


def test_un_tour_est_enregistre_assemble_et_publie(settings, run, monkeypatch, feed):
    assembled = []
    monkeypatch.setattr(pipeline, "assemble", lambda *args: assembled.append(args[2]))
    monkeypatch.setattr(chat.prompts, "store", lambda settings: type("S", (), {"resolve_all": lambda self: {}})())
    seen = {}

    def fake_answer(settings, storage, explorer, *, run_id, plan_data, message, previous):
        seen["previous"] = previous
        live.emit("text", text="Réponse.")
        return "Réponse.", [{"name": "read_file", "input": {}, "ok": True}], [{"id": "archi", "title": "Architecture", "version": 2, "how": "edit"}], {"inputTokens": 3}

    monkeypatch.setattr(chat, "answer", fake_answer)
    reply = chat.run_turn(settings, run, RUN, "t1", "Corrige le port", author="Ada")
    assert reply["status"] == "done" and reply["text"] == "Réponse." and assembled == [RUN]
    history = chat.load_history(run, RUN)
    assert [(m["role"], m["turn_id"]) for m in history] == [("user", "t1"), ("assistant", "t1")]
    assert history[0]["author"] == "Ada" and history[1]["changed_sections"][0]["id"] == "archi"

    events = [json.loads(fields["e"]) for _, fields in feed.xrange(live.stream_key(RUN))]
    assert {e["scope"] for e in events} == {"chat:t1"}
    assert [e["kind"] for e in events] == ["scope_start", "text", "status", "status", "scope_end"]
    assert events[-1]["ok"] is True and events[-1]["changed"] == ["archi"]

    # Rejouer le même tour (reprise Hatchet) ne relance pas l'agent.
    monkeypatch.setattr(chat, "answer", lambda *a, **k: pytest.fail("ne doit pas être rappelé"))
    assert chat.run_turn(settings, run, RUN, "t1", "Corrige le port")["id"] == "t1-a"

    # Le tour suivant voit le précédent ; un échec est consigné sans lever.
    def failing(*args, **kwargs):
        seen["previous2"] = kwargs["previous"]
        raise RuntimeError("clé refusée")

    monkeypatch.setattr(chat, "answer", failing)
    failed = chat.run_turn(settings, run, RUN, "t2", "Et ensuite ?")
    assert failed["status"] == "failed" and "clé refusée" in failed["error"]
    assert len(seen["previous2"]) == 2 and seen["previous"] == []
    assert len(chat.load_history(run, RUN)) == 4


def test_un_redacteur_lance_depuis_le_chat_garde_le_fil_de_sa_section(feed):
    from spec_agent import runctx

    with runctx.bind(RUN, "chat"), live.scope("chat:t1"):
        live.emit("text", text="orchestrateur")
        with runctx.bind(RUN, "régénération", "archi"):
            live.emit("text", text="rédacteur")
    events = [json.loads(fields["e"]) for _, fields in feed.xrange(live.stream_key(RUN))]
    assert [e["scope"] for e in events] == ["chat:t1", "archi"]


def test_les_passages_commentes_sont_transmis_a_l_agent():
    notes = [{"section_id": "archi", "quote": "le worker lit S3", "comment": "Précise le format.", "prefix": "Puis ", "suffix": " et"}]
    text = chat.request_text("", notes, {"archi": "Architecture"})
    assert '<commentaire n="1" section="archi" titre="Architecture">' in text
    assert "<avant>Puis </avant>" in text and "<passage>le worker lit S3</passage>" in text
    assert "<demande>Précise le format.</demande>" in text and "edit_section" in text
    assert chat.request_text("Bonjour", [], {}) == "Bonjour"
    # Un tour fait seulement de commentaires se rejoue avec un contenu non vide.
    history = [
        {"turn_id": "t", "role": "user", "text": "", "comments": notes},
        {"turn_id": "t", "role": "assistant", "text": "Corrigé."},
    ]
    assert "le worker lit S3" in chat.replay(history)[0]["content"][0]["text"]
