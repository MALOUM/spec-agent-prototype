"""Faux serveur compatible OpenAI pour tester le pipeline sans clé de modèle.

Il joue un scénario fixe : il demande `list_dir`, puis `read_file` sur un fichier
trouvé, puis renvoie une section qui cite les lignes lues. Le contenu n'a aucune
valeur : seul le câblage (outils, citations, Mermaid, assemblage) est exercé.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Débit du texte simulé : quelques mots toutes les quelques dizaines de millisecondes.
STREAM_WORDS = 3
STREAM_DELAY = float(os.environ.get("MOCK_STREAM_DELAY_MS", "40")) / 1000


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def read_pdf(messages: list[dict], user_text: str) -> str:
    """Agent QA : transcription simulée d'un PDF joint. Le texte est repris des opérateurs `Tj`
    du fichier (PDF de test, non compressé) : le premier fait le titre, les autres des paragraphes,
    le tout sous la marque de la première page demandée."""
    data = b""
    for message in messages:
        content = message.get("content")
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "file":
                encoded = str((part.get("file") or {}).get("file_data") or "")
                data = base64.b64decode(encoded.split("base64,", 1)[-1] or b"")
    asked = re.search(r"Transcris (?:la page|les pages) (\d+)", user_text) or re.search(r"contient (?:la page|les pages) (\d+)", user_text)
    page = asked.group(1) if asked else "1"
    texts = [
        re.sub(r"\\(.)", r"\1", raw.decode("cp1252", "replace")).strip()
        for raw in re.findall(rb"\(((?:\\.|[^\\)])*)\)\s*Tj", data)
    ]
    texts = [text for text in texts if text]
    if not texts:
        return f"<<<PAGE {page}>>>\n## Document simulé\n\nTexte simulé de la page {page}, transcrit par le faux modèle de lecture."
    return f"<<<PAGE {page}>>>\n## {texts[0]}\n\n" + "\n\n".join(texts[1:])


CHANGE_WORDS = re.compile(r"détaill|réécri|reecri|ajoute|modifi|corrige|restructur|complète|complete", re.IGNORECASE)


def decide_chat(messages: list[dict], system_text: str, tool_results: list[str]) -> dict:
    """Chat d'affinage : cherche, lit, puis répond ; fait réécrire une section si on le demande."""
    question = next((_text(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
    # Seuls les outils appelés depuis la dernière question comptent (les tours passés sont rejoués en texte).
    last_user = max(i for i, m in enumerate(messages) if m.get("role") == "user")
    results = [_text(m.get("content")) for m in messages[last_user + 1 :] if m.get("role") == "tool"]
    sections = re.findall(r"^- `([^`]+)` : (.+?) \(", system_text, re.MULTILINE)
    commented = re.search(r'<commentaire n="1" section="([^"]+)"', question)
    wants_change = (bool(CHANGE_WORDS.search(question)) or bool(commented)) and bool(sections)

    if not results:
        return {"tool": "search_code", "args": {"pattern": "^(class|def) ", "glob": "*.py"}}
    if len(results) == 1:
        hit = re.search(r"^([^\s:]+):(\d+):", results[0], re.MULTILINE)
        path = hit.group(1) if hit else "pyproject.toml"
        return {"tool": "read_file", "args": {"path": path, "start_line": 1, "end_line": 12}}
    header = re.search(r"^# (\S+) — lignes (\d+)-(\d+)", results[1], re.MULTILINE)
    cite = "`{0}` [{0}:L{1}-L{2}]".format(*header.groups()) if header else "le dépôt"
    if wants_change and len(results) == 2:
        target = next((sid for sid, title in sections if title.lower() in question.lower()), sections[0][0])
        if commented:
            target = commented.group(1)
        return {"tool": "rewrite_section", "args": {"section_id": target, "instructions": question[-1500:]}}
    lines = [f"Réponse simulée, après lecture de {cite}."]
    if wants_change:
        lines += ["", f"J'ai fait réécrire la section concernée par l'agent rédacteur : {results[2]}"]
    lines += ["", "> ⚠️ **Incertain** : réponse du faux modèle de test, sans analyse réelle."]
    return {"text": "\n".join(lines)}


def decide_qa(messages: list[dict], system_text: str, user_text: str) -> dict | None:
    """Agent QA : exigences, affinage, recherche, points à couvrir et cas de test simulés."""
    last_user = next((_text(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
    head = system_text.lstrip()
    if head.startswith("Tu transcris en Markdown des pages d'un document PDF"):
        return {"text": read_pdf(messages, user_text)}
    if head.startswith("Tu es analyste de test. Tu relèves"):
        items = []
        for section_id, title, body in re.findall(r'<section id="([^"]+)" titre="([^"]*)">\n(.*?)\n</section>', user_text, re.DOTALL):
            words = re.sub(r"[#*`|>]", " ", body).split()
            quote = " ".join(words[:8])
            for number, kind in enumerate(("fonctionnelle", "regle_metier"), 1):
                items.append(
                    {
                        "titre": f"{title[:40]} ({number})",
                        "enonce": f"Le système applique la règle simulée {number} de la section « {title} ».",
                        "type": kind,
                        "priorite": "haute" if number == 1 else "moyenne",
                        "criteres": ["Critère simulé."] if number == 1 else [],
                        "section": section_id,
                        "extrait": quote,
                        "testable": True,
                        "note": "",
                    }
                )
            # Lecture suivante de la même portion : une règle de plus, appuyée sur une autre phrase
            # de la section quand celle-ci est assez longue (ce qu'une relecture retrouve).
            if "Lecture indépendante n°" in user_text and len(words) >= 16:
                items.append(
                    {
                        "titre": f"{title[:40]} (3)",
                        "enonce": f"Le système applique la règle simulée 3 de la section « {title} ».",
                        "type": "regle_metier",
                        "priorite": "basse",
                        "criteres": [],
                        "section": section_id,
                        "extrait": " ".join(words[8:16]),
                        "testable": True,
                        "note": "",
                    }
                )
        return {"text": json.dumps({"exigences": items})}
    if head.startswith("Tu prépares les passages d'un document"):
        # Phrase de contexte de chaque passage : son chemin de titres dans le document.
        passages = re.findall(r'<passage n="(\d+)" titres="([^"]*)">', user_text)
        return {
            "text": json.dumps(
                {"contextes": [{"n": int(n), "contexte": f"Passage situé dans « {titles} » du document."} for n, titles in passages]}
            )
        }
    if head.startswith("Tu es analyste de test. Une longue spécification"):
        # Consolidation : dans un groupe, deux énoncés égaux à la mention « (rappel) » près sont la même règle.
        fusions = []
        for group in re.findall(r"<groupe>\n(.*?)\n</groupe>", user_text, re.DOTALL):
            same: dict[str, list[int]] = {}
            for number, statement in re.findall(r'<exigence n="(\d+)"[^>]*>\nTitre : .*?\nÉnoncé : (.*?)\n</exigence>', group, re.DOTALL):
                same.setdefault(statement.replace(" (rappel)", ""), []).append(int(number))
            fusions += [{"garder": numbers[0], "fusionner": numbers} for numbers in same.values() if len(numbers) > 1]
        return {"text": json.dumps({"fusions": fusions})}
    if head.startswith("Tu es analyste de test. Tu affines"):
        ids = re.findall(r'<exigence id="([^"]+)">', user_text)
        decisions = [
            {
                "id": rid,
                "decision": "affinee" if position == 0 else "inchangee",
                "enonce": f"Le système applique la règle simulée, précisée par le contexte ({rid}).",
                "criteres": ["Critère précisé par le document de contexte."],
                "note": "Précision simulée tirée du document de contexte.",
                "passages": ["P1"],
            }
            for position, rid in enumerate(ids)
        ]
        return {"text": json.dumps({"exigences": decisions})}
    if head.startswith("Tu prépares une recherche documentaire"):
        try:
            title = json.loads(user_text).get("titre", "exigence")
        except ValueError:
            title = "exigence"
        return {"text": json.dumps({"requetes": [f"règles {title}", f"erreurs et refus {title}"]})}
    if head.startswith("Tu tries des passages"):
        numbers = re.findall(r'<passage n="(\d+)"', user_text)
        return {"text": json.dumps({"passages": [{"n": int(n), "note": 3 if int(n) < 4 else 1} for n in numbers]})}
    if head.startswith("Tu es ingénieur de test senior. Avant d'écrire"):
        points = [
            {"id": "C1", "type": "nominal", "description": "Cas nominal simulé : la règle s'applique.", "passages": ["P1"]},
            {"id": "C2", "type": "limite", "description": "Valeur limite simulée : juste au seuil.", "passages": ["P1"]},
            {"id": "C3", "type": "erreur", "description": "Cas d'erreur simulé : la demande est refusée.", "passages": []},
        ]
        return {"text": json.dumps({"points": points, "hypotheses": ["Le seuil exact n'est pas précisé (simulé)."]})}
    if head.startswith("Tu es ingénieur de test senior. Tu écris en Gherkin"):
        feature = re.search(r"^Commence par : (Feature: .+)$", user_text, re.MULTILINE)
        header = feature.group(1) if feature else "Feature: Exigence simulée"
        label = header.split(":", 1)[1].strip()
        if last_user.startswith("Ta réponse a été contrôlée"):
            # Second passage : le point laissé de côté est couvert.
            body = [
                "  @C3 @erreur @hypothese",
                f"  Scenario: Refus simulé pour {label}",
                "    Given une demande invalide",
                "    When l'utilisateur la soumet",
                '    Then le message "Demande refusée" est affiché',
            ]
        else:
            body = [
                "  @C1 @P1 @nominal",
                f"  Scenario: Cas nominal simulé pour {label}",
                "    Given un utilisateur connecté",
                "    When il applique la règle simulée",
                "    Then le résultat attendu est affiché",
                "",
                "  @C2 @P1 @limite",
                f"  Scenario Outline: Valeur limite simulée pour {label}",
                "    Given une valeur de <valeur>",
                "    When l'utilisateur la soumet",
                '    Then la réponse est "<reponse>"',
                "",
                "    Examples:",
                "      | valeur | reponse  |",
                "      | 11     | refusée  |",
                "      | 12     | acceptée |",
            ]
        return {"text": "\n".join([header, "", *body]) + "\n"}
    return None


def embed(text: str, size: int = 64) -> list[float]:
    """Vecteur déterministe : un sac de mots haché, suffisant pour exercer la recherche hybride."""
    vector = [0.0] * size
    for word in re.findall(r"\w+", text.lower()):
        vector[hash_word(word) % size] += 1.0
    return vector


def hash_word(word: str) -> int:
    value = 0
    for char in word:
        value = (value * 31 + ord(char)) % 1_000_003
    return value


def decide_po(system_text: str, user_text: str) -> dict:
    """Agent PO : epics tirés des titres du document, deux stories par epic, affinage visible."""
    story = {
        "title": "Consulter le résultat simulé",
        "as_a": "utilisateur",
        "i_want": "voir une story produite par le faux modèle",
        "so_that": "le parcours puisse être vérifié sans clé de modèle",
        "acceptance_criteria": ["La story s'affiche dans le backlog.", "À préciser : contenu simulé."],
        "priority": "medium",
        "points": 3,
        "source": "document simulé",
    }
    if "Découpe ce document en epics" in system_text:
        titles = re.findall(r"^##\s+(.+)$", user_text, re.MULTILINE)[:3] or ["Epic simulé"]
        epics = [{"title": t.strip()[:80], "description": f"Epic simulé pour « {t.strip()[:80]} ».", "scope": t.strip()[:80]} for t in titles]
        return {"text": json.dumps({"epics": epics})}
    if "Rédige les user stories de l'epic" in system_text:
        second = {**story, "title": "Exporter le résultat simulé", "priority": "low", "points": 5}
        return {"text": json.dumps({"stories": [story, second]})}
    scope = re.search(r"<portee>(\w+)</portee>", user_text)
    demand = re.search(r"<demande>\n(.*?)\n</demande>", user_text, re.DOTALL)
    note = f"Affiné : {(demand.group(1) if demand else '').strip()[:120]}"
    element = re.search(r"<element>\n(.*?)\n</element>", user_text, re.DOTALL)
    try:
        current = json.loads(element.group(1)) if element else {}
    except json.JSONDecodeError:
        current = {}
    if scope and scope.group(1) == "story":
        target = current.get("story") or story
        return {"text": json.dumps({"stories": [{**target, "acceptance_criteria": [*target.get("acceptance_criteria", []), note]}]})}
    if scope and scope.group(1) == "epic":
        epic = current.get("epic") or {"title": "Epic simulé", "description": "", "stories": []}
        return {"text": json.dumps({"epic": {**epic, "description": (epic.get("description", "") + " " + note).strip(), "stories": [*epic.get("stories", []), story]}})}
    return {"text": json.dumps({"epic": {"title": "Epic ajouté (simulé)", "description": note, "stories": [story]}})}


def decide(messages: list[dict]) -> dict:
    tool_results = [_text(m.get("content")) for m in messages if m.get("role") == "tool"]
    user_text = "\n".join(_text(m.get("content")) for m in messages if m.get("role") == "user")

    system_text = "\n".join(_text(m.get("content")) for m in messages if m.get("role") == "system")
    qa = decide_qa(messages, system_text, user_text)
    if qa is not None:
        return qa
    if system_text.lstrip().startswith("Tu es un Product Owner"):
        return decide_po(system_text, user_text)
    # Appels simples (sans outils) de l'indexation et de la relecture : JSON minimal mais valide.
    if "pour en dresser la carte" in system_text:
        paths = re.findall(r'<fichier path="([^"]+)"', user_text)
        return {"text": json.dumps({"roles": {path: f"Rôle simulé de {path}." for path in paths}})}
    if "vue d'ensemble technique d'un dépôt" in system_text:
        return {"text": "Vue d'ensemble simulée du dépôt."}
    if "Tu vérifies les citations" in system_text:
        count = len(re.findall(r"^### Item \d+", user_text, re.MULTILINE))
        # Le premier item est mis en cause pour exercer la correction.
        items = [{"id": i, "verdict": "non" if i == 0 else "oui", "raison": "simulé" if i == 0 else ""} for i in range(count)]
        return {"text": json.dumps({"items": items})}
    if "Relève ce qui se contredit" in system_text:
        ids = re.findall(r'<section id="([^"]+)"', user_text)
        return {"text": json.dumps({"problemes": [{"sections": ids[:1], "probleme": "Contradiction simulée.", "extraits": []}]})}
    if "<defauts>" in user_text and not tool_results:
        line = re.search(r"^Le fichier .* a été lu par le modèle simulé .*$", user_text, re.MULTILINE)
        edits = [{"old": line.group(0), "new": line.group(0) + " Passage relu par le correcteur simulé."}] if line else []
        return {"text": json.dumps({"edits": edits, "non_resolus": []})}

    # Reconnu au début du prompt seulement : le dépôt analysé, cité plus loin, peut contenir ces mots.
    if system_text.lstrip().startswith("Tu es l'agent orchestrateur"):
        return decide_chat(messages, system_text, tool_results)

    if not tool_results:
        return {"tool": "list_dir", "args": {"path": ".", "depth": 1}}

    if len(tool_results) == 1:
        files = re.findall(r"^(\S+) \(\d+ o\)$", tool_results[0], re.MULTILINE)
        readme = next((f for f in files if f.lower().startswith("readme")), None)
        target = readme or (files[0] if files else "README.md")
        return {"tool": "read_file", "args": {"path": target, "start_line": 1, "end_line": 12}}

    header = re.search(r"^# (\S+) — lignes (\d+)-(\d+) sur \d+", tool_results[-1], re.MULTILINE)
    title = re.search(r"Section à rédiger : « (.+?) »", user_text)
    name = title.group(1) if title else "Section"
    lines = [f"### {name} (réponse simulée)", ""]
    if header:
        path, first, last = header.groups()
        lines.append(f"Le fichier `{path}` a été lu par le modèle simulé [{path}:L{first}-L{last}].")
    else:
        lines.append("> ⚠️ **Incertain** : aucun fichier n'a pu être lu par le modèle simulé.")
    if "Retour du relecteur" in user_text:
        lines += ["", "Cette version tient compte du retour du relecteur."]
    lines += [
        "",
        "```mermaid",
        "flowchart LR",
        '    repo["Depot"] --> agent["Agent"] --> spec["Spec"]',
        "```",
        "",
        "> ⚠️ **Incertain** : contenu produit par le faux modèle de test, sans analyse réelle.",
    ]
    return {"text": "\n".join(lines)}


# Faux Xray : tests créés par titre de scénario (un second import met à jour, il ne duplique pas).
XRAY_TESTS: dict[str, int] = {}
XRAY_ISSUES = [0]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # journal minimal
        print(f"mock-llm: {fmt % args}", flush=True)

    def do_GET(self):
        self._json(200, {"status": "ok"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        if "/xray/api/v2/" in self.path:
            self._xray(raw)
            return
        body = json.loads(raw or b"{}")
        if self.path.rstrip("/").endswith("/embeddings"):
            texts = body.get("input") or []
            texts = [texts] if isinstance(texts, str) else texts
            data = [{"object": "embedding", "index": i, "embedding": embed(str(t))} for i, t in enumerate(texts)]
            self._json(200, {"object": "list", "data": data, "model": body.get("model", "mock"),
                             "usage": {"prompt_tokens": len(texts), "total_tokens": len(texts)}})
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"message": f"chemin inconnu : {self.path}"}})
            return
        decision = decide(body.get("messages", []))
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        model = body.get("model", "mock")
        usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}

        if "tool" in decision:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {"name": decision["tool"], "arguments": json.dumps(decision["args"])},
                    }
                ],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": decision["text"]}
            finish = "stop"

        base = {"id": completion_id, "created": int(time.time()), "model": model}
        if not body.get("stream"):
            self._json(
                200,
                {**base, "object": "chat.completion", "usage": usage,
                 "choices": [{"index": 0, "message": message, "finish_reason": finish}]},
            )
            return

        chunk = {**base, "object": "chat.completion.chunk"}
        if "tool" in decision:
            deltas = [message]
        else:
            # Le texte part par petits morceaux, comme un vrai modèle : c'est ce qui permet de
            # vérifier l'affichage au fil de l'eau dans l'application.
            words = re.findall(r"\S+\s*", decision["text"])
            pieces = ["".join(words[i : i + STREAM_WORDS]) for i in range(0, len(words), STREAM_WORDS)]
            deltas = [{"role": "assistant", "content": ""}] + [{"content": piece} for piece in pieces]
        events = [{**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
        events += [
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            {**chunk, "choices": [], "usage": usage},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        for event in events:
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
            if len(deltas) > 1 and STREAM_DELAY:
                time.sleep(STREAM_DELAY)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _xray(self, raw: bytes) -> None:
        """Faux Xray Cloud (profil `mock`) : authentification, import de scénarios, plan et exécution."""
        path = self.path.split("?", 1)[0].rstrip("/")
        if path.endswith("/authenticate"):
            ok = json.loads(raw or b"{}").get("client_id") == "mock"
            self._json(200 if ok else 401, "jeton-simule" if ok else {"error": "Authentication failed."})
            return
        if self.headers.get("Authorization") != "Bearer jeton-simule":
            self._json(401, {"error": "Invalid JWT"})
            return
        if path.endswith("/import/feature"):
            project = re.search(r"projectKey=([A-Za-z0-9_]+)", self.path)
            start = raw.find(b"PK\x03\x04")
            end = raw.rfind(b"\r\n--")
            names: list[str] = []
            with zipfile.ZipFile(io.BytesIO(raw[start:end])) as archive:
                for name in archive.namelist():
                    names += re.findall(r"^\s*Scenario(?: Outline)?: (.+)$", archive.read(name).decode(), re.MULTILINE)
            tests = []
            for name in names:
                number = XRAY_TESTS.setdefault(name, len(XRAY_TESTS) + 1)
                key = f"{project.group(1) if project else 'QA'}-{number}"
                tests.append({"id": str(10000 + number), "key": key, "self": f"https://jira.example.test/rest/api/2/issue/{10000 + number}"})
            self._json(200, {"errors": [], "updatedOrCreatedTests": tests, "updatedOrCreatedPreconditions": []})
            return
        if path.endswith("/graphql"):
            body = json.loads(raw or b"{}")
            query, variables = body.get("query", ""), body.get("variables") or {}
            XRAY_ISSUES[0] += 1
            issue = {"issueId": str(20000 + XRAY_ISSUES[0]), "jira": {"key": f"QA-{900 + XRAY_ISSUES[0]}"}}
            if "createTestPlan" in query:
                data = {"createTestPlan": {"testPlan": issue, "warnings": []}}
            elif "createTestExecution" in query:
                data = {"createTestExecution": {"testExecution": issue, "warnings": []}}
            elif "addTestsToTestPlan" in query:
                data = {"addTestsToTestPlan": {"addedTests": variables.get("testIssueIds") or [], "warning": None}}
            elif "addTestExecutionsToTestPlan" in query:
                data = {"addTestExecutionsToTestPlan": {"addedTestExecutions": variables.get("testExecIssueIds") or [], "warning": None}}
            else:
                self._json(200, {"errors": [{"message": "mutation inconnue du faux Xray"}]})
                return
            self._json(200, {"data": data})
            return
        self._json(404, {"error": f"chemin inconnu : {self.path}"})

    def _json(self, status: int, obj: dict | str) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print("mock-llm: écoute sur :8080", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
