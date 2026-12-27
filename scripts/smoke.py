"""Parcours complet contre une pile démarrée : connexion, dépôt d'un zip, run, relecture, prompts, agent QA.

    python scripts/smoke.py http://localhost:8080 admin@example.com '<mot de passe>'

Ne dépend que de httpx. Avec le profil `mock`, aucune clé de modèle n'est nécessaire.
"""

from __future__ import annotations

import io
import os
import sys
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def repo_zip() -> bytes:
    """Zip du code de l'API : un petit dépôt réaliste, avec un dossier racine comme les zips GitHub."""
    backend = ROOT / "backend"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [backend / "pyproject.toml", *sorted((backend / "src").rglob("*.py"))]:
            archive.write(path, f"spec-api-main/{path.relative_to(backend)}")
    return buffer.getvalue()


QA_SPEC = """# Portail client

## Connexion

L'utilisateur se connecte avec son adresse électronique et son mot de passe. Après 5 échecs en
15 minutes, le compte est bloqué pendant 15 minutes.

## Virements

Un virement est plafonné à 3 000 euros par jour. Au-delà, la demande est refusée avec le message
« Plafond dépassé ».
"""

QA_CONTEXT = """# Politique de sécurité

## Plafonds

Le plafond de virement des comptes professionnels est de 10 000 euros par jour.
"""


def make_pdf(title: str, paragraphs: list[str], table: list[list[str]]) -> bytes:
    """Petit PDF d'une page, écrit à la main : un titre, des paragraphes, un tableau aux traits tracés."""

    def text(x: int, y: int, size: int, value: str) -> str:
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        return f"BT /F1 {size} Tf {x} {y} Td ({escaped}) Tj ET"

    lines, y = [text(56, 780, 18, title)], 748
    for paragraph in paragraphs:
        lines.append(text(56, y, 11, paragraph))
        y -= 18
    y -= 10
    widths = [110, 370]
    top = y + 14
    for row in table:
        x = 56
        for width, cell in zip(widths, row):
            lines.append(text(x + 4, y, 10, cell))
            x += width
        y -= 20
    bottom = y + 14
    for n in range(len(table) + 1):
        lines.append(f"56 {top - 20 * n} m {56 + sum(widths)} {top - 20 * n} l S")
    for x in (56, 56 + widths[0], 56 + sum(widths)):
        lines.append(f"{x} {top} m {x} {bottom} l S")
    stream = "\n".join(lines).encode("cp1252")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


QA_PDF = make_pdf(
    "Règles de virement",
    [
        "Le système applique les règles de virement du tableau ci-dessous à chaque demande.",
        "Une demande qui ne respecte pas une règle est refusée avec le message de la règle.",
    ],
    [
        ["Champ", "Règle"],
        ["IBAN", "Le système refuse un IBAN de moins de 14 caractères."],
        ["Montant", "Le système refuse un montant supérieur à 3 000 euros par jour."],
        ["Libellé", "Le système limite le libellé à 140 caractères."],
    ],
)


def long_spec() -> str:
    """Spécification plus longue que le seuil du passage unique, avec un chapitre répété à la fin."""
    chapters = ["Connexion", "Virements", "Bénéficiaires", "Relevés", "Alertes", "Profil", "Messagerie", "Cartes"]
    parts = ["# Portail client, version longue", ""]
    for chapter in chapters:
        parts += [f"## {chapter}", ""]
        parts += [
            f"Règle {n} du chapitre {chapter} : le système contrôle la valeur saisie, refuse la demande si elle "
            f"dépasse le seuil numéro {n} et affiche le message prévu pour ce cas à l'utilisateur concerné.\n"
            for n in range(1, 31)
        ]
    parts += ["## Connexion (rappel)", "", "Rappel : le système bloque le compte pendant 15 minutes après 5 échecs de connexion.", ""]
    return "\n".join(parts)


def agent_qa(call) -> None:
    """Agent QA : exigences extraites puis affinées, cas de test de deux exigences, export, envoi Xray."""

    def upload(name: str, text: str) -> dict:
        return call("PUT", "/qa/uploads/document", 201, params={"filename": name}, content=text.encode()).json()

    def wait(campaign_id: str, what: str) -> dict:
        deadline = time.monotonic() + 300
        while True:
            detail = call("GET", f"/qa/campaigns/{campaign_id}").json()
            running = [o for o in detail["operations"] if o["status"] in ("queued", "running")]
            if detail["status"] not in ("queued", "running") and not running:
                break
            if time.monotonic() > deadline:
                sys.exit(f"ÉCHEC : agent QA, {what} pas terminé en 5 minutes")
            time.sleep(2)
        failed = [o for o in detail["operations"][:1] if o["status"] != "completed"]
        if detail["status"] != "completed" or failed:
            sys.exit(f"ÉCHEC : agent QA, {what} : {detail['status']} {detail['error']} {[o['error'] for o in failed]}")
        return detail

    campaign = call(
        "POST", "/qa/campaigns", 201,
        json={"name": "Parcours QA", "spec": upload("portail.md", QA_SPEC), "context": [upload("securite.md", QA_CONTEXT)]},
    ).json()
    detail = wait(campaign["id"], "extraction des exigences")
    requirements = call("GET", f"/qa/campaigns/{campaign['id']}/requirements").json()
    refined = [r["id"] for r in requirements if r["refined"]]
    print(f"agent QA : {len(requirements)} exigences, {len(refined)} affinée(s), résumé {detail['summary']}")
    assert requirements and refined, "aucune exigence extraite ou affinée"
    if detail["summary"].get("search_mode") != "hybride":
        sys.exit(f"ÉCHEC : recherche {detail['summary'].get('search_mode')} au lieu de hybride (embeddings injoignables ?)")
    assert detail["summary"].get("extraction_mode") == "single_pass", "un document court doit être lu en un seul passage"
    assert detail["summary"].get("passages", 0) > 0, "aucun passage enregistré en base"
    assert detail["summary"].get("situated", 0) > 0, "aucun passage n'a reçu sa phrase de contexte"
    chunkers = detail["summary"].get("chunkers") or {}
    assert chunkers and set(chunkers.values()) == {"docling"}, f"documents Markdown non découpés par Docling : {chunkers}"

    chosen = [r["id"] for r in requirements[:2]]
    call("POST", f"/qa/campaigns/{campaign['id']}/generate", 202, json={"requirement_ids": chosen, "instructions": ""})
    detail = wait(campaign["id"], "génération des cas de test")
    tests = call("GET", f"/qa/campaigns/{campaign['id']}/tests").json()
    assert [t["requirement_id"] for t in tests] == chosen, "cas de test absents"
    for item in tests:
        coverage = item["coverage"]
        assert coverage["covered"] == coverage["total"] > 0 and item["passages"], f"couverture incomplète : {coverage}"
        assert not any(s["problems"] for s in item["scenarios"]), "scénario Gherkin invalide"
    print(f"agent QA : {detail['scenarios']} cas de test pour {chosen}, couverture complète")

    first = tests[0]["scenarios"][0]
    path = f"/qa/campaigns/{campaign['id']}/tests/{chosen[0]}/scenarios/{first['id']}"
    edited = call("PATCH", path, json={"gherkin": first["gherkin"].replace("Scenario: ", "Scenario: Relu, ")}).json()
    assert edited["scenarios"][0]["edited"] and edited["scenarios"][0]["name"].startswith("Relu, ")
    call("PATCH", path, 422, json={"gherkin": "Scenario: sans étape"})

    archive = zipfile.ZipFile(io.BytesIO(call("GET", f"/qa/campaigns/{campaign['id']}/export").content))
    assert len(archive.namelist()) == 2 and any("Relu, " in archive.read(n).decode() for n in archive.namelist())

    # Spécification longue : lue par parties, le document entier joint à chacune, puis les exigences
    # relevées deux fois sont réunies.
    spec = long_spec()
    long = call("POST", "/qa/campaigns", 201, json={"name": "Parcours QA long", "spec": upload("portail-long.md", spec), "context": []}).json()
    summary = wait(long["id"], "extraction sur une spécification longue")["summary"]
    assert summary.get("extraction_mode") == "in_context" and summary.get("extraction_groups", 0) >= 2, summary
    merged = [r for r in call("GET", f"/qa/campaigns/{long['id']}/requirements").json() if len(r.get("sources") or []) > 1]
    assert summary.get("merged", 0) >= 1 and merged, f"aucune exigence répétée n'a été réunie : {summary}"
    assert {s["section_title"] for s in merged[0]["sources"]} == {"Connexion", "Connexion (rappel)"}, merged[0]["sources"]
    # Chaque partie est lue deux fois : la seconde lecture retrouve des exigences que la première n'a pas relevées.
    assert summary.get("recovered", 0) >= 1, f"la seconde lecture n'a rien retrouvé : {summary}"
    print(
        f"agent QA : {len(spec)} caractères lus en {summary['extraction_groups']} parties, "
        f"{summary['recovered']} exigence(s) retrouvée(s) à la relecture, "
        f"{summary['merged']} doublon(s) réuni(s), {summary['requirements']} exigences"
    )

    # PDF avec un tableau : transcrit par le modèle de lecture (réglage par défaut), découpé par Docling.
    # EXPECT_PDF_READER=docling ou simple quand la pile est lancée avec un autre QA_PDF_READER.
    upload_pdf = call("PUT", "/qa/uploads/document", 201, params={"filename": "regles.pdf"}, content=QA_PDF).json()
    pdf = call("POST", "/qa/campaigns", 201, json={"name": "Parcours QA PDF", "spec": upload_pdf, "context": []}).json()
    summary = wait(pdf["id"], "extraction sur un PDF")["summary"]
    reader = (summary.get("readers") or {}).get("regles.pdf")
    chunker = (summary.get("chunkers") or {}).get("regles.pdf")
    quotes = " ".join(r["source"]["quote"] for r in call("GET", f"/qa/campaigns/{pdf['id']}/requirements").json())
    print(
        f"agent QA : PDF lu par {reader}, découpé par {chunker}, {summary['requirements']} exigences, "
        f"{summary['passages']} passages"
    )
    assert summary["requirements"] > 0 and summary["passages"] > 0 and quotes.strip(), "PDF non lu"
    expected = os.environ.get("EXPECT_PDF_READER", "model")
    if reader != expected:
        sys.exit(f"ÉCHEC : PDF lu par « {reader} » au lieu de « {expected} » (voir les journaux du worker ; EXPECT_PDF_READER pour un autre lecteur)")
    if chunker != "docling":
        sys.exit(f"ÉCHEC : PDF découpé par « {chunker} » au lieu du découpeur de Docling (voir les journaux du worker)")
    call("DELETE", f"/qa/campaigns/{pdf['id']}", 204)
    call("GET", f"/qa/campaigns/{pdf['id']}", 404)
    Path(os.environ.get("QA_DELETED_FILE", "/tmp/qa-deleted-campaign")).write_text(pdf["id"])  # noqa: S108 - lu par la CI

    xray = call("GET", "/qa/xray").json()
    if not xray["configured"]:
        print("agent QA : Xray non configuré, envoi non testé")
        return
    record = call(
        "POST", f"/qa/campaigns/{campaign['id']}/push",
        json={"project_key": "QA", "plan_summary": "Parcours QA", "create_execution": True},
    ).json()
    assert len(record["tests"]) == detail["scenarios"] and record["plan"] and record["execution"], record
    print(f"agent QA : {len(record['tests'])} tests envoyés, plan {record['plan']['key']}, exécution {record['execution']['key']}")


def main() -> int:
    base, email, password = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
    with httpx.Client(base_url=base, timeout=60, headers={"Origin": base}) as http:

        def call(method: str, path: str, expected: int = 200, **kwargs):
            response = http.request(method, f"/api/v1{path}", **kwargs)
            if response.status_code != expected:
                sys.exit(f"ÉCHEC {method} {path} : {response.status_code} {response.text[:400]}")
            return response

        session = call("POST", "/auth/login", json={"email": email, "password": password}).json()
        http.headers["X-CSRF-Token"] = session["csrf_token"]
        print(f"connecté : {session['user']['email']} ({session['user']['role']})")

        status = call("GET", "/system/status").json()
        for service in status["services"]:
            print(f"  {'ok ' if service['ok'] else 'KO '} {service['label']} : {service['detail']} ({service['latency_ms']} ms)")
        print(f"  modèles servis par LiteLLM : {', '.join(status['models']) or 'aucun'}")

        template = call("GET", "/templates").json()[0]
        upload = call("PUT", "/uploads/repo-zip", 201, params={"filename": "spec-api.zip"}, content=repo_zip()).json()
        print(f"zip déposé : {upload['files']} fichiers, {upload['size']} octets")
        run = call(
            "POST", "/runs", 201,
            json={"repo": "spec-api (zip)", "zip_key": upload["key"], "template_id": template["id"]},
        ).json()
        run_id = run["id"]
        print(f"run {run_id} lancé")

        deadline = time.monotonic() + 600
        seen = ""
        while True:
            detail = call("GET", f"/runs/{run_id}").json()
            line = " ".join(f"{s['name']}={s['state']}" for s in detail["steps"])
            written = sum(1 for s in detail["sections"] if s["written"])
            line += f" | sections {written}/{len(detail['sections'])}"
            if line != seen:
                print("  " + line)
                seen = line
            if detail["run"]["status"] in ("completed", "failed", "cancelled"):
                break
            if time.monotonic() > deadline:
                sys.exit("ÉCHEC : le run n'a pas terminé en 10 minutes")
            time.sleep(2)
        if detail["run"]["status"] != "completed":
            sys.exit(f"ÉCHEC : run {detail['run']['status']} : {detail['run']['error']}")
        print(f"run terminé, résumé : {detail['run']['summary']['totals']}")

        sections = call("GET", f"/runs/{run_id}/sections").json()
        spec = call("GET", f"/runs/{run_id}/spec").text
        assert len(sections) == len(template["sections"]) and spec.startswith("#"), "spec incomplète"
        first = sections[0]
        print(f"{len(sections)} sections, spec de {len(spec)} caractères ; section « {first['title']} » v{first['version']}")

        excerpt = call("GET", f"/runs/{run_id}/source", params={"path": "pyproject.toml", "start": 1, "end": 3}).json()
        print(f"extrait du dépôt : {excerpt['path']} L{excerpt['first_line']}-L{excerpt['last_line']} sur {excerpt['total_lines']}")

        call("POST", f"/runs/{run_id}/sections/{first['id']}/regenerate", 202, json={"feedback": "Sois plus précis."})
        while True:
            detail = call("GET", f"/runs/{run_id}").json()
            regeneration = detail["regenerations"][0]
            if regeneration["status"] in ("completed", "failed", "cancelled"):
                break
            if time.monotonic() > deadline:
                sys.exit("ÉCHEC : la régénération n'a pas terminé")
            time.sleep(2)
        if regeneration["status"] != "completed":
            sys.exit(f"ÉCHEC : régénération {regeneration['status']} : {regeneration['error']}")
        again = call("GET", f"/runs/{run_id}/sections").json()[0]
        history = call("GET", f"/runs/{run_id}/sections/{first['id']}/history").json()
        assert again["version"] == first["version"] + 1 and history, "la section n'a pas été régénérée"
        print(f"section régénérée : v{again['version']}, {len(history)} version(s) dans l'historique")

        prompts = call("GET", "/prompts").json()
        print(f"{len(prompts)} prompts gérés dans Langfuse : {', '.join(p['name'] for p in prompts)}")

        # Les traces arrivent dans Langfuse de façon asynchrone.
        traces = {"traces": 0}
        for _ in range(30):
            traces = call("GET", f"/runs/{run_id}/traces").json()
            if traces["traces"]:
                break
            time.sleep(2)
        print(f"traces Langfuse du run : {traces['traces']} (coût {traces['total_cost_usd']} $) {traces.get('url', '')}")
        if not traces["traces"]:
            sys.exit("ÉCHEC : aucune trace du run dans Langfuse")

        agent_qa(call)
        agent_po(call, time.monotonic() + 300)
    print("OK")
    return 0


PO_DOCUMENT = """# Boutique en ligne

## Paiement
Le client paie sa commande par carte bancaire. Un paiement refusé affiche un message.

## Compte client
Le client crée un compte avec son adresse e-mail et peut le supprimer.
"""


def agent_po(call, deadline: float) -> None:
    """Agent PO : document chargé, backlog généré, modifié, affiné. Jira n'est pas branché ici."""

    def wait(backlog_id: str, done) -> dict:
        while True:
            backlog = call("GET", f"/po/backlogs/{backlog_id}").json()
            if done(backlog):
                return backlog
            if time.monotonic() > deadline:
                sys.exit("ÉCHEC : l'agent PO n'a pas terminé")
            time.sleep(2)

    created = call(
        "POST", "/po/backlogs", 201,
        json={"title": "Backlog boutique", "document_name": "boutique.md", "content": PO_DOCUMENT},
    ).json()
    backlog = wait(created["id"], lambda b: b["status"] != "generating")
    if backlog["status"] != "ready":
        sys.exit(f"ÉCHEC : backlog {backlog['status']} : {backlog['error']}")
    stories = sum(len(epic["stories"]) for epic in backlog["epics"])
    assert backlog["epics"] and stories, "backlog vide"
    print(f"agent PO : {len(backlog['epics'])} epics, {stories} stories")

    epics = [
        {**{k: v for k, v in epic.items() if k != "jira"},
         "stories": [{k: v for k, v in story.items() if k != "jira"} for story in epic["stories"]]}
        for epic in backlog["epics"]
    ]
    epics[0]["title"] = "Paiement en ligne"
    saved = call(
        "PUT", f"/po/backlogs/{backlog['id']}",
        json={"title": backlog["title"], "epics": epics, "version": backlog["version"]},
    ).json()
    assert saved["epics"][0]["title"] == "Paiement en ligne", "modification non enregistrée"

    first = saved["epics"][0]
    call(
        "POST", f"/po/backlogs/{backlog['id']}/refine", 202,
        json={"scope": "story", "epic_id": first["id"], "story_id": first["stories"][0]["id"],
              "instruction": "Ajoute le cas du paiement refusé."},
    )
    refined = wait(backlog["id"], lambda b: b["refine"]["status"] != "running")
    if refined["refine"]["status"] != "done":
        sys.exit(f"ÉCHEC : affinage {refined['refine']['status']} : {refined['refine']['error']}")
    print(f"agent PO : story affinée ({len(refined['refine']['changed'])} élément(s) modifié(s))")

    jira = call("GET", "/jira/status").json()
    if jira["configured"]:
        print(f"Jira configuré ({jira['base_url']}) : envoi non joué par ce parcours")
    else:
        refused = call("POST", f"/po/backlogs/{backlog['id']}/push", 502, json={"project_key": "DEMO"}).json()
        assert refused["error"]["code"] == "jira_not_configured", refused
        print("Jira non configuré : l'envoi est refusé avec un message clair")
    call("DELETE", f"/po/backlogs/{backlog['id']}", 204)


if __name__ == "__main__":
    sys.exit(main())
