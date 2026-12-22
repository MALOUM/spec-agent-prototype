from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from spec_agent import prompts, runctx
from spec_agent.agent import build_model
from spec_agent.config import load_settings


@pytest.fixture(autouse=True)
def fresh_store():
    prompts.reset_store(prompts.PromptStore("", "", ""))
    yield
    prompts.reset_store()


def test_fill_replaces_known_variables_in_one_pass():
    text = prompts.fill("{{a}} puis {{ b }} et {{inconnue}} et {c}", {"a": "{{b}}", "b": "B"})
    # Le contenu inséré n'est pas relu : `{{b}}` venu d'une valeur reste tel quel.
    assert text == "{{b}} puis B et {{inconnue}} et {c}"


def test_defaults_declare_exactly_the_variables_they_use():
    for spec in prompts.SPECS.values():
        used = set(prompts._VARIABLE.findall(spec.default))
        assert used == set(spec.variables), spec.name


def test_render_without_langfuse_uses_code_default():
    text = prompts.render(prompts.SECTION_SYSTEM, language="anglais")
    assert "Langue de rédaction : anglais." in text and "{{" not in text
    assert prompts.store().get(prompts.REVIEW_VERIFY.name) == (prompts.REVIEW_VERIFY.default, None)
    assert prompts.store().sync_defaults() == {}


def test_json_examples_survive_rendering():
    text = prompts.render(prompts.REVIEW_CORRECT, title="T", markdown="corps {x}", issues="1. défaut")
    assert '{"edits": [{"old":' in text and "corps {x}" in text


class FakeLangfuse:
    """Remplace httpx.get/post : un Langfuse minimal en mémoire."""

    def __init__(self):
        self.prompts = {}
        self.down = False
        self.calls = 0

    def get(self, url, **kwargs):
        self.calls += 1
        if self.down:
            raise httpx.ConnectError("injoignable")
        name = url.rsplit("/", 1)[-1]
        request = httpx.Request("GET", url)
        if name not in self.prompts:
            return httpx.Response(404, request=request)
        return httpx.Response(200, json=self.prompts[name], request=request)

    def post(self, url, json, **kwargs):
        self.prompts[json["name"]] = {**json, "version": 1}
        return httpx.Response(201, json={}, request=httpx.Request("POST", url))


@pytest.fixture
def langfuse(monkeypatch):
    fake = FakeLangfuse()
    monkeypatch.setattr(prompts.httpx, "get", fake.get)
    monkeypatch.setattr(prompts.httpx, "post", fake.post)
    return fake


def test_sync_creates_missing_prompts_and_never_overwrites(langfuse):
    store = prompts.PromptStore("http://langfuse", "pk", "sk")
    report = store.sync_defaults()
    assert set(report) == set(prompts.SPECS) and set(report.values()) == {"créé"}
    created = langfuse.prompts["spec-section-system"]
    assert created["labels"] == ["production"] and created["tags"] == ["spec-agent"]
    assert created["config"]["variables"] == ["language"]

    langfuse.prompts["spec-section-system"]["prompt"] = "Texte modifié dans Langfuse, en {{language}}."
    assert set(store.sync_defaults().values()) == {"présent"}
    assert langfuse.prompts["spec-section-system"]["prompt"].startswith("Texte modifié")


def test_store_reads_langfuse_caches_and_falls_back(langfuse):
    store = prompts.PromptStore("http://langfuse", "pk", "sk", ttl_s=0)
    assert store.get("spec-section-system") == (prompts.SECTION_SYSTEM.default, None)  # absent de Langfuse

    langfuse.prompts["spec-section-system"] = {"prompt": "Écris en {{language}}.", "version": 3}
    assert store.get("spec-section-system") == ("Écris en {{language}}.", 3)

    # Langfuse tombe : la dernière version connue est gardée.
    langfuse.down = True
    assert store.get("spec-section-system") == ("Écris en {{language}}.", 3)

    cached = prompts.PromptStore("http://langfuse", "pk", "sk", ttl_s=60)
    langfuse.down = False
    cached.get("spec-section-system")
    calls = langfuse.calls
    cached.get("spec-section-system")
    assert langfuse.calls == calls


def test_a_run_pins_its_prompts(langfuse):
    langfuse.prompts["spec-section-system"] = {"prompt": "Version courante.", "version": 9}
    prompts.reset_store(prompts.PromptStore("http://langfuse", "pk", "sk", ttl_s=0))
    pinned = {"spec-section-system": {"text": "Version figée, {{language}}.", "version": 4}}
    with runctx.bind("run-1", "rédaction", "architecture", "o/r", pinned):
        assert prompts.render(prompts.SECTION_SYSTEM, language="fr") == "Version figée, fr."
        metadata = runctx.llm_metadata("rédaction")
    assert prompts.render(prompts.SECTION_SYSTEM, language="fr") == "Version courante."
    assert metadata["session_id"] == "run-1"
    assert metadata["trace_name"] == "rédaction · architecture"
    assert metadata["trace_id"].startswith("run-1-rédaction-architecture-")
    assert metadata["trace_metadata"]["prompt_versions"] == {"spec-section-system": 4}


def test_context_is_carried_into_thread_pools_and_sub_steps():
    assert runctx.llm_metadata("x") == {}
    with runctx.bind("run-2", "relecture", repo="o/r") as parent:

        def work(section_id):
            with runctx.sub_step("correction", section_id):
                return runctx.llm_metadata("correction")

        with ThreadPoolExecutor(max_workers=2) as pool:
            plain = list(pool.map(lambda _: runctx.current().run_id, [1]))
            carried = list(pool.map(runctx.carry(work), ["a", "b"]))
    assert plain == [""]
    assert [m["session_id"] for m in carried] == ["run-2", "run-2"]
    assert [m["trace_name"] for m in carried] == ["correction · a", "correction · b"]
    assert len({m["trace_id"] for m in carried} | {parent.trace_id}) == 3


def test_model_carries_trace_metadata_only_when_enabled(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "openai/spec-writer")
    monkeypatch.setenv("LLM_MODEL_LABEL", "anthropic/claude-sonnet-5-5")
    monkeypatch.setenv("LLM_TRACE_METADATA", "true")
    settings = load_settings()
    with runctx.bind("run-3", "rédaction", "vue-d-ensemble"):
        config = build_model(settings, "rédaction").get_config()
    assert config["params"]["extra_body"]["metadata"]["session_id"] == "run-3"
    # Alias de proxy sans « claude » dans le nom : le libellé du vrai modèle garde le cache Anthropic.
    assert config["cache_config"].strategy == "anthropic"

    assert "extra_body" not in build_model(settings).get_config()["params"]  # hors d'un run
    monkeypatch.setenv("LLM_TRACE_METADATA", "false")
    monkeypatch.setenv("PROMPT_CACHE_STRATEGY", "auto")
    with runctx.bind("run-3", "rédaction"):
        config = build_model(load_settings()).get_config()
    assert "extra_body" not in config["params"] and config["cache_config"].strategy == "auto"


def test_gateway_alias_declares_cache_points(monkeypatch):
    """Derrière la passerelle, l'alias ne dit pas quel modèle répond : la stratégie doit le déclarer."""
    monkeypatch.setenv("LLM_MODEL", "openai/spec-writer")
    monkeypatch.setenv("PROMPT_CACHE_STRATEGY", "anthropic")
    model = build_model(load_settings())
    assert model.model_info.capabilities.prompt_caching == "cache_points"
    request = model.format_request([{"role": "user", "content": [{"text": "salut"}]}], None, [{"text": "consignes"}])
    assert request["messages"][0]["content"][-1]["cache_control"] == {"type": "ephemeral"}

    monkeypatch.setenv("PROMPT_CACHE_STRATEGY", "")
    assert "model_info" not in build_model(load_settings()).get_config()
