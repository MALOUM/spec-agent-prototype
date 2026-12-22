"""Tracing dans le code : hiérarchie des observations, trace par run, lien avec le proxy LiteLLM."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from spec_agent import runctx, tracing
from spec_agent.tracing import observe


class Collector(SpanExporter):
    def __init__(self):
        self.spans = []

    def export(self, spans):
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass


_collector = Collector()
_client = None


@pytest.fixture
def spans(monkeypatch):
    """Active le tracing avec un exportateur en mémoire à la place de Langfuse."""
    global _client
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "true")
    if _client is None:
        _client = Langfuse(
            public_key="pk-test",
            secret_key="sk-test",
            base_url="http://langfuse.invalid",
            tracing_enabled=True,
            span_exporter=_collector,
        )
    _collector.spans.clear()
    monkeypatch.setattr(tracing, "_enabled", True)
    monkeypatch.setattr(tracing, "_ready", True)
    return _collector


def by_name(collector):
    tracing.flush()
    return {span.name: span for span in collector.spans}


def hex_trace(span):
    return format(span.context.trace_id, "032x")


def test_sans_configuration_rien_n_est_trace(monkeypatch):
    monkeypatch.setattr(tracing, "_ready", True)
    assert tracing.current_ids() is None
    with tracing.task("run-1", "plan"):
        assert tracing.current_ids() is None
    assert runctx.llm_metadata("appel") == {}


def test_les_taches_d_un_run_partagent_une_trace(spans):
    with tracing.task("run-1", "ingest"):
        pass
    with tracing.task("run-1", "rédaction", section_id="architecture"):
        pass
    with tracing.task("run-2", "ingest"):
        pass
    first, second, other = spans.spans[0], spans.spans[1], spans.spans[2]
    assert hex_trace(first) == hex_trace(second) == tracing.run_trace_id("run-1")
    assert hex_trace(other) == tracing.run_trace_id("run-2") != hex_trace(first)


def test_une_regeneration_a_sa_propre_trace_dans_la_session_du_run(spans):
    with tracing.task("run-1", "régénération", trace_key="run-1:regeneration:abc", section_id="s1"):
        pass
    span = spans.spans[0]
    assert hex_trace(span) != tracing.run_trace_id("run-1")
    assert span.attributes["session.id"] == "run-1"


def test_observe_imbrique_les_fonctions_sous_la_tache(spans):
    @observe(name="outil", as_type="tool", capture_output=False)
    def tool(path: str) -> str:
        return "contenu secret du dépôt"

    @observe(name="agent", as_type="agent", capture_input=False, capture_output=False)
    def agent(settings: dict) -> str:
        return tool("src/app.py")

    with tracing.task("run-1", "rédaction", section_id="s1"):
        agent({"llm_api_key": "sk-ne-doit-pas-sortir"})

    found = by_name(spans)
    root, agent_span, tool_span = found["rédaction · s1"], found["agent"], found["outil"]
    assert agent_span.parent.span_id == root.context.span_id
    assert tool_span.parent.span_id == agent_span.context.span_id
    assert tool_span.attributes["langfuse.observation.type"] == "tool"
    dumped = " ".join(str(dict(span.attributes)) for span in spans.spans)
    assert "sk-ne-doit-pas-sortir" not in dumped
    assert "contenu secret du dépôt" not in dumped
    assert "src/app.py" in dumped  # l'argument de l'outil, lui, est utile et sans risque


def test_les_appels_au_modele_sont_rattaches_a_l_observation_en_cours(spans):
    with tracing.task("run-1", "relecture"), runctx.bind("run-1", "relecture", repo="a/b"):
        metadata = runctx.llm_metadata("contrôle des citations")
        headers = runctx.llm_headers()
        ids = tracing.current_ids()
    assert runctx.llm_headers() == {}  # hors de toute tâche : aucun en-tête
    assert ids[0] == tracing.run_trace_id("run-1")
    assert headers == {"traceparent": f"00-{ids[0]}-{ids[1]}-01"}
    assert "existing_trace_id" not in metadata and metadata["session_id"] == "run-1"
    assert metadata["session_id"] == "run-1"
    assert "trace_id" not in metadata and "trace_name" not in metadata


def test_le_contexte_suit_les_fils_des_pools(spans):
    @observe(name="lot")
    def batch(n: int) -> int:
        return n

    with tracing.task("run-1", "index"), ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(runctx.carry(batch), [1, 2]))

    root = by_name(spans)["index"]
    lots = [span for span in spans.spans if span.name == "lot"]
    assert len(lots) == 2
    assert all(span.parent and span.parent.span_id == root.context.span_id for span in lots)


def test_une_erreur_est_marquee_sur_l_observation(spans):
    with pytest.raises(ValueError), tracing.task("run-1", "plan"):
        raise ValueError("template vide")
    span = spans.spans[0]
    assert span.status.status_code.name == "ERROR" or span.attributes.get("langfuse.observation.level") == "ERROR"


def test_identifiant_de_trace_identique_cote_api():
    # L'API recalcule cet identifiant sans le SDK (backend/src/spec_api/infrastructure/tracing.py).
    import hashlib

    assert tracing.run_trace_id("run-1") == hashlib.sha256(b"run-1").hexdigest()[:32]


def test_un_outil_reste_sous_l_agent_meme_appele_depuis_un_autre_contexte(spans):
    """Strands appelle les outils sous ses propres spans, non exportés : l'outil garde l'agent pour parent."""
    from opentelemetry import context as otel_context

    made = {}

    @observe(name="agent", as_type="agent", capture_input=False, capture_output=False)
    def agent():
        @tracing.bound
        @observe(name="outil", as_type="tool", capture_output=False)
        def tool(path: str) -> str:
            return path

        made["tool"] = tool
        # Appel depuis un contexte vierge, comme le ferait une bibliothèque tierce.
        token = otel_context.attach(otel_context.Context())
        try:
            tool("a.py")
        finally:
            otel_context.detach(token)

    with tracing.task("run-1", "rédaction"):
        agent()
    found = by_name(spans)
    assert found["outil"].parent.span_id == found["agent"].context.span_id
    assert made["tool"].__name__ == "tool"
