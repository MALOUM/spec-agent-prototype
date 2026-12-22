import json

import pytest

from spec_agent import index
from spec_agent.config import load_settings
from spec_agent.repo import RepoExplorer


@pytest.fixture
def explorer(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("import b\n\ndef fa():\n    return 1\n")
    (tmp_path / "src" / "b.py").write_text("def fb():\n    return 2\n")
    (tmp_path / "poetry.lock").write_text("x")
    (tmp_path / "empty.py").write_text("")
    return RepoExplorer(tmp_path)


def test_candidates_and_batches(explorer):
    files = index.candidate_files(explorer)
    assert [p for p, _ in files] == ["src/a.py", "src/b.py"]
    assert index.make_batches([("a", 10), ("b", 40_000), ("c", 10)]) == [["a"], ["b"], ["c"]]
    assert len(index.make_batches([(str(i), 10) for i in range(9)])) == 3


def test_parse_json_variants():
    assert index.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert index.parse_json('Voici : {"a": 1} fin') == {"a": 1}
    with pytest.raises(ValueError):
        index.parse_json("rien")


def test_clean_fiche_drops_invalid_lines():
    raw = {
        "role": "Rôle",
        "symbols": [
            {"name": "f", "kind": "function", "lines": "3-4", "summary": "s"},
            {"name": "g", "lines": "L9-L99"},
            {"summary": "sans nom"},
        ],
        "notes": [{"text": "n", "lines": "L2"}],
    }
    fiche = index.clean_fiche(raw, "src/a.py", 4)
    assert [s["lines"] for s in fiche["symbols"]] == ["L3-L4", ""]
    assert fiche["notes"] == [{"text": "n", "lines": "L2"}]
    assert "[src/a.py:L3-L4]" in index.render_fiche(fiche)


def test_batch_falls_back_to_single_files(explorer, monkeypatch):
    calls = []

    def fake_complete(settings, model, system, user, max_tokens):
        paths = [line.split('"')[1] for line in user.splitlines() if line.startswith("<fichier")]
        calls.append(paths)
        if len(paths) > 1:  # réponse coupée : JSON invalide
            return '{"fiches": [{"path": "src/a.py", "role": "A"', {"inputTokens": 10, "outputTokens": 5}
        fiches = [{"path": p, "role": f"Rôle de {p}", "symbols": []} for p in paths]
        return json.dumps({"fiches": fiches}), {"inputTokens": 10, "outputTokens": 5}

    monkeypatch.setattr(index, "_complete", fake_complete)
    fiches, usage = index.index_batch(load_settings(), explorer, ["src/a.py", "src/b.py"])
    assert [f["path"] for f in fiches] == ["src/a.py", "src/b.py"]
    assert calls == [["src/a.py", "src/b.py"], ["src/a.py"], ["src/b.py"]]
    assert usage == {"inputTokens": 30, "outputTokens": 15}


def test_used_by_and_catalog():
    catalog = [
        {"path": "src/pkg/a.py", "lines": 4, "role": "A", "symbols": ["fa"], "depends_on": ["pkg.b", "os"]},
        {"path": "src/pkg/b.py", "lines": 2, "role": "B", "symbols": [], "depends_on": []},
    ]
    index.add_used_by(catalog)
    assert catalog[1]["used_by"] == ["src/pkg/a.py"]
    assert "Utilisé par : src/pkg/a.py" in index.render_catalog(catalog)
    compact = index.render_catalog(catalog, "compact")
    assert compact.splitlines() == ["- src/pkg/a.py (4 lignes) : A", "- src/pkg/b.py (2 lignes) : B"]


def test_no_fiche_selection_when_disabled(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("aucun appel au modèle attendu")

    monkeypatch.setattr(index, "_complete", boom)
    monkeypatch.setenv("INDEX_MAX_FICHES", "0")
    assert index.select_paths(load_settings(), [{"path": "a.py"}], "Titre", "") == ([], {})
