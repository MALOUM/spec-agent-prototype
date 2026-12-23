"""Parcours complet contre une pile démarrée : connexion, dépôt d'un zip, run, relecture, prompts.

    python scripts/smoke.py http://localhost:8080 admin@example.com '<mot de passe>'

Ne dépend que de httpx. Avec le profil `mock`, aucune clé de modèle n'est nécessaire.
"""

from __future__ import annotations

import io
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
