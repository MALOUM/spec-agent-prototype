"""Agent PO : découpage en epics, stories par epic, affinage. Le modèle est le faux modèle de test."""

import json
import sys
from pathlib import Path

import pytest

from spec_agent import po, prompts
from spec_agent.config import load_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mock_llm"))
import server as mock_llm  # noqa: E402

DOCUMENT = "# Boutique\n\n## Paiement\nPayer par carte.\n\n## Compte client\nCréer un compte.\n"


class MemoryStorage:
    def __init__(self):
        self.objects = {}

    def put_json(self, key, obj):
        self.objects[key] = json.dumps(obj)

    def put_text(self, key, text, content_type=""):
        self.objects[key] = text

    def get_text(self, key):
        return self.objects[key]

    def get_json(self, key):
        return json.loads(self.objects[key])

    def exists(self, key):
        return key in self.objects


@pytest.fixture
def storage():
    store = MemoryStorage()
    store.put_text(po.document_key("b1"), DOCUMENT)
    return store


@pytest.fixture
def model(monkeypatch):
    """Les appels partent vers le scénario du faux modèle, avec les vrais prompts."""
    prompts.reset_store(prompts.PromptStore("", "", ""))
    calls = []

    def fake_complete(settings, model, system, user, max_tokens, generation="", reasoning=""):
        calls.append({"system": system, "user": user, "generation": generation})
        answer = mock_llm.decide([{"role": "system", "content": system}, {"role": "user", "content": user}])
        return answer["text"], {"inputTokens": 10, "outputTokens": 5}

    monkeypatch.setattr(po, "_complete", fake_complete)
    yield calls
    prompts.reset_store()


def test_generate_writes_epics_then_their_stories(storage, model):
    result = po.generate(load_settings(), storage, "b1", "français")
    assert [epic["title"] for epic in result["epics"]] == ["Paiement", "Compte client"]
    assert all(len(epic["stories"]) == 2 for epic in result["epics"])
    story = result["epics"][0]["stories"][0]
    assert story["as_a"] == "utilisateur" and story["points"] == 3 and story["priority"] == "medium"
    ids = [s["id"] for epic in result["epics"] for s in epic["stories"]] + [e["id"] for e in result["epics"]]
    assert len(set(ids)) == len(ids)
    # Un appel pour le plan, un par epic ; le document et le plan des epics partent à chaque fois.
    assert len(model) == 3 and all(DOCUMENT in call["user"] for call in model)
    assert "1. Paiement" in model[1]["user"] and "{{" not in model[1]["system"]
    assert storage.get_json(po.backlog_key("b1"))["usage"] == {"inputTokens": 30, "outputTokens": 15}
    assert storage.get_json(po.progress_key("b1")) | {"at": ""} == {"phase": "stories", "done": 2, "total": 2, "at": ""}


def test_unreadable_answer_is_asked_again_then_reported(storage, monkeypatch):
    prompts.reset_store(prompts.PromptStore("", "", ""))
    answers = iter(["pas du JSON", json.dumps({"epics": [{"title": "Seul"}]}), "{coupé", "toujours rien"])
    monkeypatch.setattr(po, "_complete", lambda *a, **k: (next(answers), {"inputTokens": 1, "outputTokens": 1}))
    settings = load_settings()
    epics, usage = po.plan_epics(settings, DOCUMENT, "français")
    assert [e["title"] for e in epics] == ["Seul"] and usage["inputTokens"] == 2
    with pytest.raises(po.BacklogError, match="lisible"):
        po.plan_epics(settings, DOCUMENT, "français")
    prompts.reset_store()


def test_empty_document_and_no_epic_are_refused(storage, monkeypatch):
    prompts.reset_store(prompts.PromptStore("", "", ""))
    monkeypatch.setattr(po, "_complete", lambda *a, **k: ('{"epics": []}', {}))
    with pytest.raises(po.BacklogError, match="aucun epic"):
        po.generate(load_settings(), storage, "b1")
    storage.put_text(po.document_key("b1"), "  \n")
    with pytest.raises(po.BacklogError, match="vide"):
        po.generate(load_settings(), storage, "b1")
    prompts.reset_store()


def test_clean_story_tolerates_what_a_model_returns():
    story = po.clean_story(
        {"id": "inconnu", "title": "", "i_want": "payer", "acceptance_criteria": "un seul", "points": "4", "priority": "URGENT"}
    )
    assert story["title"] == "payer" and story["acceptance_criteria"] == ["un seul"]
    assert story["points"] == 3 and story["priority"] == "medium" and story["id"] != "inconnu"
    assert po.clean_story({"id": "s1", "title": "T", "points": None}, {"s1"})["id"] == "s1"
    assert po.clean_story({"points": 3}) is None and po.clean_story("texte") is None
    twice = po.clean_stories([{"id": "s1", "title": "A"}, {"id": "s1", "title": "B"}], {"s1"})
    assert twice[0]["id"] == "s1" and twice[1]["id"] != "s1"


def _request(storage, turn, **body):
    storage.put_json(po.refine_request_key("b1", turn), {"language": "français", "outline": "1. Paiement", **body})


def test_refine_story_keeps_its_id_and_epic_gains_a_story(storage, model):
    epic = po.generate(load_settings(), storage, "b1")["epics"][0]
    target = epic["stories"][0]

    _request(storage, "t1", scope="story", epic=epic, story_id=target["id"], instruction="Ajoute le cas du refus")
    result = po.refine(load_settings(), storage, "b1", "t1")
    assert result["scope"] == "story" and result["epic_id"] == epic["id"] and result["story_id"] == target["id"]
    assert result["stories"][0]["id"] == target["id"]
    assert result["stories"][0]["acceptance_criteria"][-1] == "Affiné : Ajoute le cas du refus"
    # Rejouer le même tour (reprise Hatchet) ne rappelle pas le modèle.
    calls = len(model)
    assert po.refine(load_settings(), storage, "b1", "t1") == result and len(model) == calls

    _request(storage, "t2", scope="epic", epic=epic, instruction="Complète")
    result = po.refine(load_settings(), storage, "b1", "t2")["epic"]
    assert result["id"] == epic["id"] and len(result["stories"]) == 3
    assert [s["id"] for s in result["stories"][:2]] == [s["id"] for s in epic["stories"]]

    _request(storage, "t3", scope="new_epic", instruction="Un epic sur la sécurité")
    added = po.refine(load_settings(), storage, "b1", "t3")["epic"]
    assert added["title"] == "Epic ajouté (simulé)" and added["id"] != epic["id"] and len(added["stories"]) == 1

    _request(storage, "t4", scope="story", epic=epic, story_id="absente", instruction="x")
    with pytest.raises(po.BacklogError):
        po.refine(load_settings(), storage, "b1", "t4")


def test_failure_is_written_for_the_screen(storage):
    po.record_failure(storage, "b1", po.BacklogError("Le document chargé est vide."))
    assert storage.get_json(po.error_key("b1"))["message"] == "Le document chargé est vide."
    po.record_failure(storage, "b1", RuntimeError("boum"), "t9")
    assert storage.get_json(po.error_key("b1", "t9"))["message"] == "boum"
