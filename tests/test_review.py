import json

import pytest

from spec_agent import review
from spec_agent.config import load_settings
from spec_agent.repo import RepoExplorer

CODE = "\n".join(f"ligne {n}" for n in range(1, 21)) + "\n"
SECTION = """### Titre

La fonction fait A [src/a.py:L2-L4] et B [src/a.py:L10].
Elle appelle aussi C [src/absent.py:L1].
Il y a trois modules.
"""


@pytest.fixture
def explorer(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(CODE)
    return RepoExplorer(tmp_path)


def test_claims_and_excerpt(explorer):
    claims = review.citation_claims(SECTION)
    assert [c["label"] for c in claims] == ["src/a.py:L2-L4", "src/a.py:L10", "src/absent.py:L1"]
    assert claims[0]["line"].startswith("La fonction fait A")
    assert claims[0]["raw"] == "[src/a.py:L2-L4]"
    text = review.excerpt(explorer, "src/a.py", 15, 16)
    assert text.splitlines()[0] == "3: ligne 3" and text.splitlines()[-1] == "20: ligne 20"
    assert review.excerpt(explorer, "src/absent.py", 1, 1) is None
    assert review.excerpt(explorer, "src/a.py", 19, 30) is None


def test_verify_citations_skips_invalid_and_survives_bad_answers(explorer, monkeypatch):
    seen = []

    def fake_complete(settings, model, system, user, max_tokens, generation="", reasoning=""):
        seen.append(user)
        items = [
            {"id": 0, "verdict": "oui", "raison": "", "lignes": "L3"},
            {"id": 1, "verdict": "NON", "raison": "pas montré", "lignes": "L12-L13"},
        ]
        return json.dumps({"items": items}), {"inputTokens": 7, "outputTokens": 3}

    monkeypatch.setattr(review, "_complete", fake_complete)
    verdicts, usage = review.verify_citations(load_settings(), explorer, SECTION)
    assert [(v["label"], v["verdict"]) for v in verdicts] == [("src/a.py:L2-L4", "oui"), ("src/a.py:L10", "non")]
    assert "src/absent.py" not in seen[0] and usage == {"inputTokens": 7, "outputTokens": 3}
    # Une plage n'est retenue que pour une citation mise en cause.
    assert [v["better"] for v in verdicts] == [None, (12, 13)]

    monkeypatch.setattr(review, "_complete", lambda *a, **k: ("désolé", {"inputTokens": 1, "outputTokens": 1}))
    verdicts, _ = review.verify_citations(load_settings(), explorer, SECTION)
    assert {v["verdict"] for v in verdicts} == {"inconnu"}


def test_contradictions_keep_known_sections(monkeypatch):
    answer = {
        "problemes": [
            {"sections": ["a", "zzz"], "probleme": "Trois modules annoncés, deux listés.", "extraits": ["trois modules"]},
            {"sections": ["zzz"], "probleme": "Section inconnue."},
        ]
    }
    monkeypatch.setattr(review, "_complete", lambda *a, **k: (json.dumps(answer), {"inputTokens": 1, "outputTokens": 1}))
    problems, _ = review.find_contradictions(load_settings(), [{"id": "a", "title": "A", "markdown": "x"}])
    assert problems == [{"sections": ["a"], "problem": "Trois modules annoncés, deux listés.", "quotes": ["trois modules"]}]


def test_issues_order_and_scope():
    verdicts = [
        {"label": "a.py:L1", "line": "phrase 1", "verdict": "partiel", "reason": "lignes décalées"},
        {"label": "a.py:L2", "line": "phrase 2", "verdict": "non", "reason": "absent"},
        {"label": "a.py:L3", "line": "phrase 3", "verdict": "oui", "reason": ""},
    ]
    contradictions = [
        {"sections": ["s1", "s2"], "problem": "Décompte.", "quotes": ["trois"]},
        {"sections": ["s3"], "problem": "Ailleurs.", "quotes": []},
    ]
    issues = review.section_issues(verdicts, contradictions, "s1", ["x.py:L9 (fichier introuvable)"], ["diagramme 1 : err"])
    # La citation seulement imprécise (a.py:L1) n'est pas envoyée au correcteur.
    assert len(issues) == 4
    assert issues[0].startswith("Citation invalide") and issues[1].startswith("Diagramme Mermaid")
    assert "a.py:L2" in issues[2] and "avec la section s2" in issues[3]
    assert "a.py:L1" in review.section_issues(verdicts, [], "s1", [], [], include_imprecise=True)[-1]
    verdicts[1]["fixed"] = True  # plage déjà reportée : plus rien à corriger pour elle
    assert len(review.section_issues(verdicts, [], "s1", [], [])) == 0
    assert review.section_issues([verdicts[2]], contradictions[1:], "s1", [], []) == []


def test_apply_edits_only_when_unambiguous():
    text = "Il y a trois modules.\nIl y a deux tests.\nfin fin"
    edits = [
        {"old": "Il y a trois modules.", "new": "Il y a deux modules."},
        {"old": "fin", "new": "FIN"},  # présent deux fois : refusé
        {"old": "absent", "new": "x"},
        {"old": "  Il y a deux tests.  ", "new": "Il y a quatre tests."},  # espaces autour : accepté
        "pas un objet",
    ]
    fixed, applied, rejected = review.apply_edits(text, edits)
    assert fixed == "Il y a deux modules.\nIl y a quatre tests.\nfin fin"
    assert (applied, rejected) == (2, 3)


def test_mermaid_errors_without_checker(monkeypatch, tmp_path):
    monkeypatch.setenv("MERMAID_CHECK", str(tmp_path / "absent.mjs"))
    assert review.mermaid_errors("```mermaid\nflowchart LR\n a --> b\n```") is None


def test_line_ranges_are_fixed_only_when_safe(explorer):
    claim = {"first": 10, "last": 10}
    assert review.suggested_range("L8-L9", claim, 20) == (8, 9)
    assert review.suggested_range("8", claim, 20) == (8, 8)
    assert review.suggested_range("L10", claim, 20) is None  # identique à la citation
    assert review.suggested_range("L30-L40", claim, 200) is None  # hors de l'extrait montré
    assert review.suggested_range("vers la fin", claim, 20) is None

    text = "A fait X [src/a.py:L10].\nB fait Y [src/a.py:L10].\nRépété [src/a.py:L3].\nRépété [src/a.py:L3].\n"
    verdicts = [
        {"line": "A fait X [src/a.py:L10].", "path": "src/a.py", "raw": "[src/a.py:L10]", "better": (8, 9)},
        {"line": "B fait Y [src/a.py:L10].", "path": "src/a.py", "raw": "[src/a.py:L10]", "better": None},
        {"line": "Répété [src/a.py:L3].", "path": "src/a.py", "raw": "[src/a.py:L3]", "better": (4, 4)},
        {"line": "Plusieurs plages.", "path": "src/a.py", "raw": "", "better": (1, 2)},
    ]
    fixed, count = review.fix_line_ranges(text, verdicts)
    # Seule la première ligne change : la même citation reste intacte ailleurs, et une ligne
    # présente deux fois n'est pas touchée.
    assert fixed == "A fait X [src/a.py:L8-L9].\nB fait Y [src/a.py:L10].\nRépété [src/a.py:L3].\nRépété [src/a.py:L3].\n"
    assert count == 1 and verdicts[0]["fixed"] is True


def test_citations_sans_verdict_sont_redemandees_une_fois(explorer, monkeypatch):
    calls = []

    def fake_complete(settings, model, system, user, max_tokens, generation="", reasoning=""):
        calls.append(user)
        # Premier appel : le second item est oublié. Second appel : il ne reste que lui (id 0).
        return json.dumps({"items": [{"id": 0, "verdict": "oui"}]}), {"inputTokens": 5, "outputTokens": 1}

    monkeypatch.setattr(review, "_complete", fake_complete)
    verdicts, usage = review.verify_citations(load_settings(), explorer, SECTION)
    assert [v["verdict"] for v in verdicts] == ["oui", "oui"]
    assert len(calls) == 2 and "### Item 1" not in calls[1]
    assert usage == {"inputTokens": 10, "outputTokens": 2}
