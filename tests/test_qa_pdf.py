"""Agent QA : lecture des PDF par le modèle, par lots de pages."""

import base64
import io
import re
import types

import pytest
from pypdf import PdfReader, PdfWriter

from spec_agent import index, qa, qa_docs, qa_pdf
from test_qa import MemoryStorage, _settings, campaign, mock_llm  # noqa: F401 - fixtures partagées


def make_pdf(pages: int, outline: bool = False) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    if outline:
        chapter = writer.add_outline_item("1. Connexion", 0)
        writer.add_outline_item("1.1 Mot de passe", 1, parent=chapter)
        writer.add_outline_item("2. Virements", 2)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class Memory:
    def __init__(self):
        self.texts = {}

    def get(self, key):
        return self.texts.get(key)

    def put(self, key, text):
        self.texts[key] = text


def fake_reader(calls, limit_pages=None, cut_from=10**9):
    """Faux modèle : transcrit chaque page jointe (page de contexte comprise) sous sa marque."""

    def complete(settings, model, system, user, limit, name, **more):
        (filename, mime, data), = more["files"]
        count = len(PdfReader(io.BytesIO(data)).pages)
        numbers = [int(n) for n in re.findall(r"pages? (\d+)", user.split("Le fichier joint contient", 1)[1])]
        first = numbers[0]
        calls.append({"model": model, "user": user, "pages": count, "first": first, "mime": mime, "name": name, "reasoning": more.get("reasoning")})
        text = "\n".join(f"<<<PAGE {n}>>>\n## Titre {n}\n\nTexte de la page {n}, assez long pour compter." for n in range(first, first + count))
        asked = count - (1 if "pour le contexte" in user else 0)
        tokens = limit if asked >= cut_from else 50 * count
        return text, {"inputTokens": 100 * count, "outputTokens": tokens}

    return complete


def test_pages_are_grouped_in_batches_and_only_the_asked_pages_are_kept():
    assert qa_pdf.page_batches(25, 10) == [(1, 10), (11, 20), (21, 25)] and qa_pdf.page_batches(3, 10) == [(1, 3)]
    answer = "<<<PAGE 10>>>\nfin de la page dix\n<<<PAGE 11>>>\n## Onze\n\ntexte\n\n<<< page 12 >>>\nsuite"
    assert qa_pdf.keep_pages(answer, 11, 12) == ("## Onze\n\ntexte\n\nsuite", 0), "la page de contexte est écartée"
    assert qa_pdf.keep_pages("<<<PAGE 11>>>\ntexte", 11, 13) == ("texte", 2), "deux pages sans marque"
    assert qa_pdf.keep_pages("```markdown\nsans marque\n```", 1, 2) == ("sans marque", 2), "sans marque, tout est gardé"
    assert qa_pdf.keep_pages("fin de phrase\n<<<PAGE 5>>>\nsuite", 5, 5)[0] == "fin de phrase\n\nsuite"
    assert qa_pdf.keep_pages("déjà dit\n<<<PAGE 4>>>\ncontexte\n<<<PAGE 5>>>\nsuite", 5, 5)[0] == "suite"


def test_a_long_pdf_is_read_by_batches_with_the_previous_page_and_the_outline(monkeypatch):
    calls = []
    monkeypatch.setattr(qa_pdf, "_complete", fake_reader(calls))
    settings = _settings(llm_model_reader="lecteur", qa_pdf_batch_pages=10)
    cache = Memory()
    text, info = qa_pdf.read_pdf(settings, "regles.pdf", make_pdf(25, outline=True), cache)
    calls.sort(key=lambda call: call["first"])
    assert [(call["first"], call["pages"]) for call in calls] == [(1, 10), (10, 11), (20, 6)], "chaque lot reçoit la page qui le précède"
    assert all(call["model"] == "lecteur" and call["mime"] == "application/pdf" and call["reasoning"] == "none" for call in calls)
    assert "Transcris-les toutes" in calls[0]["user"] and "La page 10 n'est jointe que pour le contexte" in calls[1]["user"]
    assert all("- 1. Connexion\n  - 1.1 Mot de passe\n- 2. Virements" in call["user"] for call in calls), "même plan pour tous les lots"
    assert [int(n) for n in re.findall(r"## Titre (\d+)", text)] == list(range(1, 26)), "chaque page une fois, dans l'ordre"
    assert "<<<PAGE" not in text
    assert info["pages"] == 25 and info["batches"] == 3 and info["calls"] == 3 and info["cached"] == 0 and info["unmarked"] == 0
    assert info["usage"] == {"inputTokens": 2700, "outputTokens": 1350}
    # Tâche rejouée : les lots gardés ne sont pas relus.
    calls.clear()
    again, info = qa_pdf.read_pdf(settings, "regles.pdf", make_pdf(25, outline=True), cache)
    assert again == text and calls == [] and info["cached"] == 3 and info["usage"] == {}
    # Un lot manquant est seul relu.
    del cache.texts[next(key for key in cache.texts if key.startswith("0011-0020"))]
    qa_pdf.read_pdf(settings, "regles.pdf", make_pdf(25, outline=True), cache)
    assert [(call["first"], call["pages"]) for call in calls] == [(10, 11)]


def test_a_cut_answer_splits_the_batch_down_to_the_single_page(monkeypatch):
    calls = []
    monkeypatch.setattr(qa_pdf, "_complete", fake_reader(calls, cut_from=3))
    cache = Memory()
    text, info = qa_pdf.read_pdf(_settings(qa_pdf_batch_pages=8), "dense.pdf", make_pdf(8), cache)
    assert [int(n) for n in re.findall(r"## Titre (\d+)", text)] == list(range(1, 9))
    assert info["split"] == 3 and info["calls"] == 7 and info["cut"] == 0, "8 pages, puis 4 et 4, puis quatre lots de 2"
    assert sorted(key[:9] for key in cache.texts) == ["0001-0002", "0003-0004", "0005-0006", "0007-0008"]
    # Une page seule dont la réponse est coupée est gardée telle quelle, signalée, et non mise en cache.
    calls.clear()
    monkeypatch.setattr(qa_pdf, "_complete", fake_reader(calls, cut_from=1))
    cache = Memory()
    text, info = qa_pdf.read_pdf(_settings(qa_pdf_batch_pages=2), "dense.pdf", make_pdf(2), cache)
    assert info["cut"] == 2 and "Titre 1" in text and "Titre 2" in text and cache.texts == {}


def test_the_model_reads_pdfs_and_simple_reading_takes_over_when_it_cannot(monkeypatch):
    calls = []
    monkeypatch.setattr(qa_pdf, "_complete", fake_reader(calls))
    text, meta = qa_docs.read_document(_settings(), "regles.pdf", make_pdf(3))
    assert meta["reader"] == "model" and meta["pages"] == 3 and meta["fallback"] == "" and meta["usage"]["inputTokens"] == 300
    assert meta["model"]["batches"] == 1 and "usage" not in meta["model"]
    assert [piece["headings"] for piece in meta["pieces"]] == [["Titre 1"], ["Titre 2"], ["Titre 3"]], "découpé d'après les titres transcrits"
    # Le modèle refuse le fichier : lecture simple du texte, et le suivi dit pourquoi.
    def refuse(*a, **k):
        raise RuntimeError("le modèle n'accepte pas les PDF")

    monkeypatch.setattr(qa_pdf, "_complete", refuse)
    monkeypatch.setattr(qa_docs, "_pdf_to_text", lambda data: "## Page 1\n\nTexte extrait simplement, assez long pour être lu.")
    text, meta = qa_docs.read_document(_settings(), "regles.pdf", make_pdf(3))
    assert meta["reader"] == "simple" and "RuntimeError" in meta["fallback"] and "Texte extrait simplement" in text
    # Réglage « simple » : le modèle n'est pas appelé. Trop de pages : refus avant tout appel.
    monkeypatch.setattr(qa_pdf, "_complete", lambda *a, **k: pytest.fail("modèle appelé"))
    _, meta = qa_docs.read_document(_settings(qa_pdf_reader="simple"), "regles.pdf", make_pdf(3))
    assert meta["reader"] == "simple" and meta["fallback"] == ""
    with pytest.raises(qa_docs.DocumentError, match="3 pages : la limite est de 2"):
        qa_docs.read_document(_settings(qa_max_pages=2), "regles.pdf", make_pdf(3))
    # Une transcription vide est un document illisible, pas un document vide accepté.
    monkeypatch.setattr(qa_pdf, "_complete", lambda *a, **k: ("<<<PAGE 1>>>\n", {"inputTokens": 1, "outputTokens": 1}))
    with pytest.raises(qa_docs.DocumentError, match="pas de texte lisible"):
        qa_docs.read_document(_settings(), "vide.pdf", make_pdf(1))


def test_ingestion_keeps_the_transcribed_batches_with_the_document_and_counts_the_tokens(campaign, monkeypatch):  # noqa: F811
    settings, storage, _, _ = campaign
    settings = type(settings)(**{**settings.__dict__, "qa_pdf_batch_pages": 2})
    calls = []
    monkeypatch.setattr(qa_pdf, "_complete", fake_reader(calls))
    storage.put_bytes("qa/c9/documents/regles/original.pdf", make_pdf(5))
    documents = [{"id": "regles", "key": "qa/c9/documents/regles/original.pdf", "filename": "regles.pdf", "role": "spec"}]
    found = qa.ingest_documents(settings, storage, "c9", documents)
    assert len(calls) == 3 and found.usage["inputTokens"] == 700
    assert len([key for key in storage.list_keys("qa/c9/documents/regles/pdf/")]) == 3
    meta = storage.get_json("qa/c9/documents/regles/meta.json")
    assert meta["reader"] == "model" and meta["chunker"] == "docling" and meta["model"]["batches"] == 3 and "usage" not in meta
    assert storage.get_json("qa/c9/ingest.json")["readers"] == {"regles.pdf": "model"}
    assert {chunk.section_title for chunk in found.chunks} == {f"Titre {n}" for n in range(1, 6)}
    # La lecture a échoué après coup (texte non enregistré) : les lots gardés servent à la reprise.
    for key in ("sections.json", "meta.json", "text.md", "pieces.json"):
        del storage.objects[f"qa/c9/documents/regles/{key}"]
    calls.clear()
    qa.ingest_documents(settings, storage, "c9", documents)
    assert calls == []


def test_a_file_is_sent_as_a_file_block_and_stays_out_of_the_traces(monkeypatch):
    sent, traced = {}, {}

    def completion(model, messages, max_tokens, **kwargs):
        sent.update(model=model, messages=messages)
        usage = types.SimpleNamespace(prompt_tokens=7, completion_tokens=3, prompt_tokens_details=None, cost=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="ok"))], usage=usage)

    class Observed:
        def finish(self, *a):
            pass

    class Generation:
        def __init__(self, name, model, messages, params):
            traced.update(messages=messages)

        def __enter__(self):
            return Observed()

        def __exit__(self, *a):
            return False

    from spec_agent import llmtrace

    monkeypatch.setattr(index.litellm, "completion", completion)
    monkeypatch.setattr(llmtrace, "generation", Generation)
    text, counts = index._complete(_settings(), "lecteur", "système", "question", 100, "lecture du PDF", files=[("p.pdf", "application/pdf", b"%PDF-1.4 x")])
    assert text == "ok" and counts == {"inputTokens": 7, "outputTokens": 3}
    parts = sent["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "question"}
    assert parts[1] == {
        "type": "file",
        "file": {"filename": "p.pdf", "file_data": "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.4 x").decode()},
    }
    assert traced["messages"][1]["content"][1] == {"type": "text", "text": "[fichier joint : p.pdf, 10 octets]"}
    assert "base64" not in str(traced["messages"])
