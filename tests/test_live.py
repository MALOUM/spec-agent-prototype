"""Fil d'activité en direct : événements publiés par le worker dans Redis."""

import json

import fakeredis
import pytest

from spec_agent import live, runctx


@pytest.fixture
def feed():
    client = fakeredis.FakeRedis(decode_responses=True)
    live.configure("redis://test", client)
    yield client
    live.configure("")


def events(client, run_id="run-1"):
    return [json.loads(fields["e"]) for _, fields in client.xrange(live.stream_key(run_id))]


def test_sans_redis_rien_ne_casse():
    live.configure("")
    with runctx.bind("run-1", "rédaction", "s1"):
        live.emit("text", text="bonjour")
        live.status("rien")


def test_sans_run_rien_n_est_publie(feed):
    live.emit("text", text="hors contexte")
    assert feed.keys("*") == []


def test_le_texte_est_regroupe_et_range_dans_la_section(feed, monkeypatch):
    monkeypatch.setattr(live, "TEXT_FLUSH_S", 3600)
    with runctx.bind("run-1", "rédaction", "architecture"):
        stream = live.text_stream()
        for token in ["Le ", "service ", "écoute"]:
            stream(data=token)
        stream(current_tool_use={"name": "read_file"})  # autres événements Strands : ignorés
        assert events(feed) == []  # pas un événement par token
        stream.flush()
    (event,) = events(feed)
    assert event["kind"] == "text" and event["text"] == "Le service écoute"
    assert event["scope"] == "architecture" and event["step"] == "rédaction"


def test_un_long_texte_part_sans_attendre(feed, monkeypatch):
    monkeypatch.setattr(live, "TEXT_FLUSH_S", 3600)
    with runctx.bind("run-1", "rédaction", "s1"):
        stream = live.text_stream()
        stream(data="x" * (live.TEXT_FLUSH_CHARS + 1))
    assert len(events(feed)) == 1


def test_un_outil_annonce_son_appel_apres_le_texte_deja_ecrit(feed, monkeypatch):
    monkeypatch.setattr(live, "TEXT_FLUSH_S", 3600)

    @live.tool_events
    def read_file(path: str, start_line: int = 1) -> str:
        return "ligne 1\nligne 2\nSECRET=valeur"

    with runctx.bind("run-1", "rédaction", "s1"):
        stream = live.text_stream()
        stream(data="Je lis le fichier.")
        assert read_file(path="src/app.py", start_line=3).startswith("ligne 1")
    text, start, end = events(feed)
    assert [text["kind"], start["kind"], end["kind"]] == ["text", "tool_start", "tool_end"]
    assert start["name"] == "read_file" and start["input"] == {"path": "src/app.py", "start_line": 3}
    assert end["id"] == start["id"] and end["ok"] is True and end["summary"] == "3 lignes"
    # Le contenu lu dans le dépôt ne passe pas par le fil.
    assert "SECRET" not in json.dumps(events(feed))


def test_une_erreur_d_outil_est_signalee(feed):
    @live.tool_events
    def read_file(path: str) -> str:
        return "Erreur : fichier introuvable"

    with runctx.bind("run-1", "rédaction", "s1"):
        read_file(path="absent.py")
    end = events(feed)[-1]
    assert end["ok"] is False and "introuvable" in end["summary"]


def test_la_relecture_et_la_preparation_ont_leur_propre_fil(feed):
    with runctx.bind("run-1", "relecture"), runctx.sub_step("correction", "s1"):
        live.status("Correction", state="running", key="correct-s1")
    with runctx.bind("run-1", "index"):
        live.status("Carte du dépôt")
    live.emit("status", run_id="run-1", scope=live.PREP, message="Plan")
    review, index, plan = events(feed)
    assert review["scope"] == live.REVIEW and review["section"] == "s1" and review["key"] == "correct-s1"
    assert index["scope"] == live.PREP and plan["scope"] == live.PREP


def test_le_flux_est_borne_et_expire(feed):
    with runctx.bind("run-1", "rédaction", "s1"):
        live.emit("text", text="a")
    assert 0 < feed.ttl(live.stream_key("run-1")) <= live.STREAM_TTL_S


def test_une_panne_redis_ne_fait_pas_echouer_la_tache():
    class Broken:
        def pipeline(self):
            raise ConnectionError("redis injoignable")

    live.configure("redis://test", Broken())
    try:
        with runctx.bind("run-1", "rédaction", "s1"):
            live.emit("text", text="a")
            live.emit("text", text="b")
    finally:
        live.configure("")
