import stat
import zipfile

import pytest

from spec_agent.citations import check_section
from spec_agent.repo import RepoError, RepoExplorer, extract_zip, normalize_repo


def make_zip(path, entries, symlink=None):
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "/etc/passwd")


@pytest.fixture
def explorer(tmp_path):
    zip_path = tmp_path / "repo.zip"
    make_zip(
        zip_path,
        {
            "owner-repo-abc/README.md": "# Titre\nligne 2\nligne 3\n",
            "owner-repo-abc/src/app.py": "import os\n\ndef main():\n    return os.getcwd()\n",
            "owner-repo-abc/node_modules/x/index.js": "ignored",
            "owner-repo-abc/../../evil.txt": "evil",
            "owner-repo-abc/bin.dat": b"\0\1\2",
        },
        symlink="owner-repo-abc/link",
    )
    return RepoExplorer(extract_zip(zip_path, tmp_path / "repo"))


def test_extract_strips_root_and_blocks_escape(explorer, tmp_path):
    assert (explorer.root / "README.md").is_file()
    assert not (tmp_path / "evil.txt").exists()
    assert not (explorer.root.parent / "evil.txt").exists()
    assert not (explorer.root / "link").exists()


def test_tools(explorer):
    listing = explorer.list_dir(".")
    assert "src/" in listing and "node_modules" not in listing
    content = explorer.read_file("src/app.py", 3, 4)
    assert "lignes 3-4 sur 4" in content and "    3| def main():" in content
    assert "src/app.py:3:" in explorer.search_code(r"def \w+", "*.py")
    assert explorer.find_files("*.py") == "src/app.py"
    assert "binaire" in explorer.read_file("bin.dat")
    with pytest.raises(RepoError):
        explorer.resolve("../outside")


def test_citation_checks(explorer):
    markdown = (
        "Ok [README.md:L1-L3] et [src/app.py:L3].\n"
        "Faux [README.md:L2-L99] et [absent.py:L1].\n"
        "> ⚠️ **Incertain** : à vérifier.\n"
        "```mermaid\nflowchart LR\n  a --> b\n```\n"
        "```mermaid\npas un diagramme\n```\n"
    )
    checks = check_section(markdown, explorer)
    assert checks["citations"] == 4
    assert len(checks["invalid_citations"]) == 2
    assert checks["uncertainties"] == 1
    assert checks["mermaid_blocks"] == 2 and len(checks["mermaid_issues"]) == 1


def test_normalize_repo():
    assert normalize_repo("https://github.com/pallets/click.git") == "pallets/click"
    assert normalize_repo("pallets/click") == "pallets/click"
    with pytest.raises(RepoError):
        normalize_repo("not a repo")


def test_citation_variants(explorer):
    markdown = "A [README.md:1-3] B [src/app.py:L1-L2, L4] C [src/app.py:2, 9] D [note: 12] E [x:1]"
    checks = check_section(markdown, explorer)
    assert checks["citations"] == 6  # « [note: 12] » n'est pas une citation
    assert checks["invalid_citations"] == ["src/app.py:L9 (le fichier a 4 lignes)", "x:L1 (fichier introuvable)"]


def test_repair_abbreviated_citation_paths(explorer):
    from spec_agent.citations import check_section, repair_paths

    (explorer.root / "lib").mkdir()
    (explorer.root / "lib" / "util.py").write_text("a\nb\n")
    (explorer.root / "src" / "util.py").write_text("a\nb\n")
    text = "Voir [app.py:L3-L4], [src/app.py:L1], [util.py:L1] et [absent.py:L1]."
    fixed, count = repair_paths(text, explorer)
    # app.py est unique : complété. util.py est ambigu et absent.py introuvable : laissés tels quels.
    assert fixed == "Voir [src/app.py:L3-L4], [src/app.py:L1], [util.py:L1] et [absent.py:L1]."
    assert count == 1
    assert len(check_section(fixed, explorer)["invalid_citations"]) == 2


def test_project_files_are_given_with_line_numbers(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "tests.yml").write_text("on: push\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('x')\n", encoding="utf-8")
    text = RepoExplorer(tmp_path).project_files()
    assert "# pyproject.toml — lignes 1-2 sur 2" in text and '    2| name = "demo"' in text
    assert "# .github/workflows/tests.yml" in text and "app.py" not in text
    assert text.index("pyproject.toml") < text.index("tests.yml")  # ordre stable : le préfixe reste en cache
    assert RepoExplorer(tmp_path).project_files(max_chars=40) == ""
