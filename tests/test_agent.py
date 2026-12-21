import shutil

import pytest
from strands.types.exceptions import MaxTokensReachedException

from spec_agent import repopack
from spec_agent.agent import build_system_prompt, run_with_continuation

OVERVIEW = {"file_count": 2, "top_extensions": [(".py", 2)], "tree": "src/\n  app.py"}


def system(mode, pack="", code_only=False):
    blocks = build_system_prompt(
        language="français",
        repo="o/r",
        commit_sha="abc",
        overview=OVERVIEW,
        context_mode=mode,
        repo_pack=pack,
        code_only=code_only,
    )
    return blocks[0]["text"], blocks[1]["text"]


def test_system_prompt_modes():
    _, full = system("full", "PACK")
    assert "<depot>\nPACK" in full
    _, compact = system("map", "PACK")
    assert "<carte_du_depot>" in compact and "read_file" in compact
    _, code_map = system("map", "PACK", code_only=True)
    assert "ne couvre que le code" in code_map and "src/\n  app.py" in code_map
    _, tools = system("tools")
    assert "src/\n  app.py" in tools and "<depot>" not in tools


def test_system_prompt_is_identical_across_sections():
    # Le préfixe ne dépend pas de la section : condition pour partager le cache de prompt.
    assert system("full", "PACK") == system("full", "PACK")


class FakeAgent:
    def __init__(self, cuts):
        self.cuts = cuts
        self.messages = []
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if self.cuts:
            self.messages.append({"role": "assistant", "content": [{"text": self.cuts.pop(0)}]})
            raise MaxTokensReachedException("coupé")
        return "fin."


def test_continuation_joins_partial_text():
    agent = FakeAgent(["début, ", "milieu, "])
    text, count = run_with_continuation(agent, "rédige")
    assert text == "début, milieu, fin." and count == 2
    assert agent.prompts[0] == "rédige" and "coupée" in agent.prompts[1]


def test_continuation_gives_up():
    with pytest.raises(MaxTokensReachedException):
        run_with_continuation(FakeAgent(["a", "b", "c"]), "rédige")


@pytest.mark.skipif(shutil.which("repomix") is None, reason="repomix non installé")
def test_repopack_modes(tmp_path, monkeypatch):
    config = tmp_path / "repomix.config.json"
    config.write_text('{"output": {"style": "markdown", "fileSummary": false}}')
    monkeypatch.setattr(repopack, "CONFIG_PATH", config)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def main():\n    return 1\n")
    full = repopack.build_context(repo, tmp_path / "work", 100_000)
    assert full["mode"] == "full" and full["tokens"] > 0
    assert "1: def main():" in open(full["path"]).read()
    assert repopack.build_context(repo, tmp_path / "work", 1)["mode"] == "tools"
    assert repopack.build_context(repo, tmp_path / "work", 0)["mode"] == "tools"
