import json

import pytest

from spec_agent import index
from spec_agent.config import load_settings
from spec_agent.repo import RepoExplorer

APP = '''"""Application."""
from pkg.models import User, MAX_USERS

LIMIT = 3


class Service:
    def create(self, name):
        def local():
            return 1
        return User(name)


def main():
    return Service().create("a")
'''
MODELS = "MAX_USERS = 10\n\n\nclass User:\n    def __init__(self, name):\n        self.name = name\n"
README = "# Projet\n\nTexte.\n\n## Installation\n\n```\n# pas un titre\n```\n\n## Usage\nFin.\n"


@pytest.fixture
def explorer(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "app.py").write_text(APP)
    (tmp_path / "pkg" / "models.py").write_text(MODELS)
    (tmp_path / "README.md").write_text(README)
    (tmp_path / "conf.toml").write_text("[server]\nport = 1\n\n[db]\nurl = 'x'\n")
    (tmp_path / "web.ts").write_text("export const App = () => 1;\nexport function run(): number { return 1; }\n")
    (tmp_path / "srv.go").write_text("package main\n\ntype Store struct{}\n\nfunc (s *Store) Get() int { return 1 }\n")
    (tmp_path / "uv.lock").write_text("x")
    (tmp_path / "empty.py").write_text("")
    return RepoExplorer(tmp_path)


def by_path(entries):
    return {entry["path"]: entry for entry in entries}


def names(entry):
    return [(s["name"], s["first"], s["last"]) for s in entry["symbols"]]


def test_scan_code_symbols_with_exact_lines(explorer):
    entries = by_path(index.scan_repo(explorer))
    assert "uv.lock" not in entries and "empty.py" not in entries
    # Les définitions locales à une fonction (local) ne sont pas relevées.
    assert names(entries["pkg/app.py"]) == [
        ("LIMIT", 4, 4),
        ("Service", 7, 11),
        ("Service.create", 8, 11),
        ("main", 14, 15),
    ]
    assert names(entries["pkg/models.py"]) == [("MAX_USERS", 1, 1), ("User", 4, 6), ("User.__init__", 5, 6)]
    assert [n for n, _, _ in names(entries["web.ts"])] == ["App", "run"]
    assert [n for n, _, _ in names(entries["srv.go"])] == ["Store", "Get"]


def test_scan_documents_and_config(explorer):
    entries = by_path(index.scan_repo(explorer))
    # Le « # pas un titre » dans un bloc de code n'est pas un titre.
    assert names(entries["README.md"]) == [("Projet", 1, 4), ("Installation", 5, 10), ("Usage", 11, 12)]
    assert names(entries["conf.toml"]) == [("server", 1, 3), ("db", 4, 5)]


def test_links_between_files(explorer):
    entries = by_path(index.scan_repo(explorer))
    models, app = entries["pkg/models.py"], entries["pkg/app.py"]
    assert models["used_by"] == ["pkg/app.py"]
    assert app["used_by"] == []
    assert models["rank"] > app["rank"]
    refs = {s["name"]: s["refs"] for s in models["symbols"]}
    assert refs["User"] == 1 and refs["MAX_USERS"] == 1


def test_roles_are_batched_and_reused(explorer, monkeypatch):
    calls = []

    def fake_complete(settings, model, system, user, max_tokens, generation="", reasoning=""):
        import re

        paths = re.findall(r'<fichier path="([^"]+)"', user)
        calls.append(paths)
        # Le premier appel oublie un fichier : il est redemandé une fois.
        answer = paths[1:] if len(calls) == 1 else paths
        return json.dumps({"roles": {p: f"Rôle de {p}" for p in answer}}), {"inputTokens": 10, "outputTokens": 5}

    monkeypatch.setattr(index, "_complete", fake_complete)
    settings = load_settings()
    entries = index.scan_repo(explorer)
    known: dict[str, str] = {}
    result = index.describe_files(settings, entries, known)
    assert len(calls) == 2 and len(calls[1]) == 1
    assert result["described"] == len(entries) and result["reused"] == 0
    assert result["usage"] == {"inputTokens": 20, "outputTokens": 10}
    assert all(entry["role"].startswith("Rôle de ") for entry in entries)

    # Nouvelle version du dépôt : un seul fichier change, lui seul est redécrit.
    (explorer.root / "pkg" / "models.py").write_text(MODELS + "\nEXTRA = 1\n")
    calls.clear()
    calls.append([])  # évite l'oubli simulé du premier appel
    entries = index.scan_repo(explorer)
    result = index.describe_files(settings, entries, known)
    assert calls[1:] == [["pkg/models.py"]]
    assert result["described"] == 1 and result["reused"] == len(entries) - 1


def test_catalog_fits_budget_and_keeps_every_file(explorer):
    entries = index.scan_repo(explorer)
    for entry in entries:
        entry["role"] = "Rôle."
    full = index.render_catalog(entries)
    assert "Service.create L8-L11" in full and "utilisé par : pkg/app.py" in full
    small = index.render_catalog(entries, max_chars=250)
    assert "symboles" not in small
    assert all(f"- {entry['path']} (" in small for entry in entries)
    assert "[pkg/app.py:L8-L11]" in index.render_symbols(by_path(entries)["pkg/app.py"])


def test_parse_json():
    assert index.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert index.parse_json('Voici : {"a": 1} fin') == {"a": 1}
    with pytest.raises(ValueError):
        index.parse_json("rien")
