from __future__ import annotations

import json
from typing import Any

from conftest import Client, make_client
from fakes import Fakes
from spec_api.domain.jira import JiraIssueType
from spec_api.domain.runs import RunStatus

DOCUMENT = (
    "# Boutique\n\n## Paiement\nLe client paie par carte bancaire.\n\n## Compte\nLe client crée un compte.\n"
)
BODY = {"title": "Backlog boutique", "document_name": "spec.md", "content": DOCUMENT, "language": "français"}


def story(title: str, **extra: Any) -> dict[str, Any]:
    return {
        "title": title,
        "as_a": "client",
        "i_want": f"{title.lower()}",
        "so_that": "gagner du temps",
        "acceptance_criteria": ["Le montant est affiché."],
        "priority": "high",
        "points": 5,
        "source": "Paiement",
        **extra,
    }


GENERATED = {
    "model": "modèle-test",
    "document_truncated": False,
    "usage": {"inputTokens": 10},
    "epics": [
        {
            "id": "e1",
            "title": "Paiement",
            "description": "Payer une commande.",
            "scope": "Paiement",
            "stories": [story("Payer par carte", id="s1"), story("Recevoir un reçu", id="s2")],
        },
        {
            "id": "e2",
            "title": "Compte",
            "description": "Gérer son compte.",
            "stories": [story("Créer un compte", id="s3")],
        },
    ],
}


async def ready_backlog(client: Client, fakes: Fakes) -> dict[str, Any]:
    created = await client.post("/api/v1/po/backlogs", json=BODY)
    assert created.status_code == 201, created.text
    backlog_id = created.json()["id"]
    fakes.store.put_json_now(f"po/{backlog_id}/backlog.json", GENERATED)
    fakes.engine.finish(fakes.engine.started[-1]["id"])
    return (await client.get(f"/api/v1/po/backlogs/{backlog_id}")).json()


def editable(backlog: dict[str, Any]) -> list[dict[str, Any]]:
    """Ce que l'écran renvoie : les epics sans leurs liens Jira."""
    epics = json.loads(json.dumps(backlog["epics"]))
    for epic in epics:
        epic.pop("jira")
        for item in epic["stories"]:
            item.pop("jira")
    return epics


async def test_document_becomes_a_backlog(client: Client, fakes: Fakes) -> None:
    created = await client.post("/api/v1/po/backlogs", json=BODY)
    assert created.status_code == 201 and created.json()["status"] == "generating"
    backlog_id = created.json()["id"]
    started = fakes.engine.started[-1]
    assert started["kind"] == "backlog" and started["backlog_id"] == backlog_id
    assert started["language"] == "français" and started["user"] == "admin@example.com"
    assert await fakes.store.get_text(f"po/{backlog_id}/document.md") == DOCUMENT

    fakes.store.put_json_now(f"po/{backlog_id}/progress.json", {"phase": "stories", "done": 1, "total": 2})
    waiting = (await client.get(f"/api/v1/po/backlogs/{backlog_id}")).json()
    assert waiting["status"] == "generating" and waiting["progress"] == {
        "phase": "stories",
        "done": 1,
        "total": 2,
    }
    assert waiting["epics"] == []

    fakes.store.put_json_now(f"po/{backlog_id}/backlog.json", GENERATED)
    fakes.engine.finish(started["id"])
    listed = (await client.get("/api/v1/po/backlogs")).json()
    assert [(b["status"], b["epic_count"], b["story_count"]) for b in listed] == [("ready", 2, 3)]
    ready = (await client.get(f"/api/v1/po/backlogs/{backlog_id}")).json()
    assert ready["model"] == "modèle-test" and ready["created_by_name"] == "Administrateur"
    assert [e["title"] for e in ready["epics"]] == ["Paiement", "Compte"]
    assert ready["epics"][0]["stories"][0] == {**story("Payer par carte", id="s1"), "jira": None}

    download = await client.get(f"/api/v1/po/backlogs/{backlog_id}/document")
    assert download.text == DOCUMENT and 'filename="spec.md"' in download.headers["content-disposition"]
    assert (await client.delete(f"/api/v1/po/backlogs/{backlog_id}")).status_code == 204
    assert (await client.get(f"/api/v1/po/backlogs/{backlog_id}")).status_code == 404
    assert not await fakes.store.list_keys(f"po/{backlog_id}/")


async def test_invalid_documents_and_ids_are_refused(client: Client, fakes: Fakes) -> None:
    for content in ("trop court", "binaire \x00 " + "x" * 100):
        refused = await client.post("/api/v1/po/backlogs", json={**BODY, "content": content})
        assert refused.status_code == 422
    assert (await client.post("/api/v1/po/backlogs", json={**BODY, "title": "  "})).status_code == 422
    assert not fakes.engine.started
    assert (await client.get("/api/v1/po/backlogs/../../etc")).status_code == 404
    assert (await client.get("/api/v1/po/backlogs/" + "a" * 32)).status_code == 404


async def test_only_accounts_with_the_application_get_in(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    member = {"email": "m@example.com", "display_name": "M", "password": "Mot-de-passe-membre-1"}
    created = await client.post("/api/v1/users", json={**member, "apps": ["specifications"]})
    async with make_client(app) as other:
        assert (await other.login(member["email"], member["password"])).status_code == 200
        assert (await other.get("/api/v1/po/backlogs")).status_code == 403
        assert (await other.post("/api/v1/po/backlogs", json=BODY)).status_code == 403
        opened = await client.patch(f"/api/v1/users/{created.json()['id']}", json={"apps": ["po"]})
        assert opened.json()["apps"] == ["po"]
        assert (await other.get("/api/v1/po/backlogs")).status_code == 200
        assert (await other.get("/api/v1/runs")).status_code == 403
        # La connexion Jira est commune : elle reste lisible quel que soit l'accès.
        assert (await other.get("/api/v1/jira/status")).status_code == 200


async def test_failed_generation_tells_why_and_can_be_retried(client: Client, fakes: Fakes) -> None:
    backlog_id = (await client.post("/api/v1/po/backlogs", json=BODY)).json()["id"]
    fakes.store.put_json_now(
        f"po/{backlog_id}/error.json", {"message": "Le modèle n'a pas répondu.", "hint": "Relancez."}
    )
    fakes.engine.finish(fakes.engine.started[-1]["id"], RunStatus.FAILED, "__hatchet_error_metadata__")
    failed = (await client.get(f"/api/v1/po/backlogs/{backlog_id}")).json()
    assert failed["status"] == "failed" and failed["error"] == "Le modèle n'a pas répondu. Relancez."
    assert (
        await client.put(f"/api/v1/po/backlogs/{backlog_id}", json={"title": "x", "epics": [], "version": 1})
    ).status_code == 409

    retried = await client.post(f"/api/v1/po/backlogs/{backlog_id}/retry")
    assert retried.status_code == 200 and retried.json()["status"] == "generating"
    assert len(fakes.engine.started) == 2 and not await fakes.store.exists(f"po/{backlog_id}/error.json")
    assert (await client.post(f"/api/v1/po/backlogs/{backlog_id}/retry")).status_code == 409


async def test_user_edits_are_saved_and_conflicts_detected(client: Client, fakes: Fakes) -> None:
    backlog = await ready_backlog(client, fakes)
    url = f"/api/v1/po/backlogs/{backlog['id']}"
    epics = editable(backlog)
    epics[0]["title"] = "Paiement en ligne"
    epics[0]["stories"][0]["acceptance_criteria"].append("Le paiement refusé affiche un message.")
    epics[0]["stories"].append(story("Payer en trois fois", points=4))  # pas d'identifiant, points hors suite
    del epics[1]
    saved = await client.put(url, json={"title": "Backlog v2", "epics": epics, "version": backlog["version"]})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["title"] == "Backlog v2" and body["version"] == backlog["version"] + 1
    assert [e["title"] for e in body["epics"]] == ["Paiement en ligne"]
    added = body["epics"][0]["stories"][2]
    assert added["title"] == "Payer en trois fois" and added["id"] and added["points"] is None
    assert len(body["epics"][0]["stories"][0]["acceptance_criteria"]) == 2

    stale = await client.put(url, json={"title": "Autre", "epics": epics, "version": backlog["version"]})
    assert stale.status_code == 409 and "modifié entre-temps" in stale.json()["error"]["message"]
    # Le lien Jira n'est pas un champ que l'écran peut écrire.
    epics[0]["jira"] = {"key": "X-1", "url": "http://x"}
    assert (
        await client.put(url, json={"title": "t", "epics": epics, "version": body["version"]})
    ).status_code == 422


async def test_agent_refines_a_story_an_epic_or_adds_an_epic(client: Client, fakes: Fakes) -> None:
    backlog = await ready_backlog(client, fakes)
    url = f"/api/v1/po/backlogs/{backlog['id']}"
    ask = {"scope": "story", "epic_id": "e1", "story_id": "s1", "instruction": "Découpe en deux stories"}
    assert (await client.post(f"{url}/refine", json={**ask, "story_id": "absente"})).status_code == 404
    pending = await client.post(f"{url}/refine", json=ask)
    assert pending.status_code == 202 and pending.json()["refine"]["status"] == "running"
    started = fakes.engine.started[-1]
    assert started["kind"] == "backlog-refine" and started["backlog_id"] == backlog["id"]
    request = await fakes.store.get_json(f"po/{backlog['id']}/refine/{started['turn_id']}.request.json")
    assert request["scope"] == "story" and request["story_id"] == "s1" and request["epic"]["id"] == "e1"
    assert request["epic"]["stories"][0]["jira"] is None
    assert request["outline"].startswith("1. Paiement\n   - Payer par carte")

    # Pendant que l'agent travaille, ni modification ni envoi ni second affinage.
    locked = {"title": "t", "epics": editable(backlog), "version": pending.json()["version"]}
    assert (await client.put(url, json=locked)).status_code == 409
    assert (await client.post(f"{url}/refine", json=ask)).status_code == 409
    assert (await client.post(f"{url}/push", json={"project_key": "DEMO"})).status_code == 409

    result = {
        "scope": "story",
        "epic_id": "e1",
        "story_id": "s1",
        "stories": [story("Saisir sa carte", id="s1"), story("Valider le paiement", id="s2")],
    }
    fakes.store.put_json_now(f"po/{backlog['id']}/refine/{started['turn_id']}.json", result)
    fakes.engine.finish(started["id"])
    refined = (await client.get(url)).json()
    titles = [s["title"] for s in refined["epics"][0]["stories"]]
    assert titles == ["Saisir sa carte", "Valider le paiement", "Recevoir un reçu"]
    ids = [s["id"] for s in refined["epics"][0]["stories"]]
    # « s2 » existait déjà : la story ajoutée par l'agent reçoit un identifiant neuf.
    assert ids[0] == "s1" and ids[2] == "s2" and ids[1] not in ("s1", "s2")
    assert refined["refine"]["status"] == "done" and refined["refine"]["changed"] == ids[:2]

    added = await client.post(
        f"{url}/refine", json={"scope": "new_epic", "instruction": "Ajoute la sécurité"}
    )
    turn = fakes.engine.started[-1]
    new_epic = {
        "id": "e1",
        "title": "Sécurité",
        "description": "Protéger.",
        "stories": [story("Se connecter")],
    }
    fakes.store.put_json_now(
        f"po/{backlog['id']}/refine/{turn['turn_id']}.json", {"scope": "new_epic", "epic": new_epic}
    )
    fakes.engine.finish(turn["id"])
    assert added.status_code == 202
    grown = (await client.get(url)).json()
    assert [e["title"] for e in grown["epics"]] == ["Paiement", "Compte", "Sécurité"]
    assert grown["epics"][2]["id"] != "e1"

    await client.post(f"{url}/refine", json={"scope": "epic", "epic_id": "e2", "instruction": "Détaille"})
    turn = fakes.engine.started[-1]
    fakes.store.put_json_now(
        f"po/{backlog['id']}/refine/{turn['turn_id']}.error.json", {"message": "Le modèle n'a pas répondu."}
    )
    fakes.engine.finish(turn["id"], RunStatus.FAILED, "boum")
    failed = (await client.get(url)).json()
    assert (
        failed["refine"]["status"] == "failed" and failed["refine"]["error"] == "Le modèle n'a pas répondu."
    )
    assert [e["title"] for e in failed["epics"]] == ["Paiement", "Compte", "Sécurité"]
    # Un affinage en échec ne bloque pas la suite.
    again = {"title": failed["title"], "epics": editable(failed), "version": failed["version"]}
    assert (await client.put(url, json=again)).status_code == 200


async def test_push_creates_then_updates_without_duplicates(client: Client, fakes: Fakes) -> None:
    backlog = await ready_backlog(client, fakes)
    url = f"/api/v1/po/backlogs/{backlog['id']}"
    assert (await client.post(f"{url}/push", json={"project_key": "pas valide"})).status_code == 422

    pushed = await client.post(f"{url}/push", json={"project_key": "demo"})
    assert pushed.status_code == 200, pushed.text
    report = pushed.json()
    assert (report["created"], report["updated"], report["unchanged"], report["errors"]) == (5, 0, 0, [])
    jira = fakes.jira.issues
    assert [(k, d.summary, d.parent_key, d.issue_type_id) for k, d in jira.items()] == [
        ("DEMO-1", "Paiement", "", "10000"),
        ("DEMO-2", "Payer par carte", "DEMO-1", "10001"),
        ("DEMO-3", "Recevoir un reçu", "DEMO-1", "10001"),
        ("DEMO-4", "Compte", "", "10000"),
        ("DEMO-5", "Créer un compte", "DEMO-4", "10001"),
    ]
    description = jira["DEMO-2"].description
    assert "**En tant que** client, **je veux** payer par carte, **afin de** gagner du temps." in description
    assert "## Critères d'acceptation\n\n- Le montant est affiché." in description
    assert "Estimation : 5 points · Priorité : haute · Source : Paiement" in description
    assert jira["DEMO-2"].labels == ("agent-po",)
    after = report["backlog"]
    assert after["jira_project_key"] == "DEMO" and after["pushed_count"] == 5
    assert after["epics"][0]["stories"][0]["jira"]["key"] == "DEMO-2"
    assert after["epics"][0]["stories"][0]["jira"]["url"].endswith("/browse/DEMO-2")

    # Rien n'a changé : rien n'est renvoyé.
    again = (await client.post(f"{url}/push", json={"project_key": "DEMO"})).json()
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 5)

    # Une story modifiée est mise à jour, une story supprimée dans Jira est recréée, une nouvelle est créée.
    epics = editable(again["backlog"])
    epics[0]["stories"][0]["title"] = "Payer par carte bancaire"
    epics[1]["stories"].append(story("Supprimer son compte"))
    saved = await client.put(url, json={"title": "t", "epics": epics, "version": again["backlog"]["version"]})
    assert saved.json()["epics"][0]["stories"][0]["jira"]["key"] == "DEMO-2"
    fakes.jira.gone.add("DEMO-3")
    epics = editable(saved.json())
    epics[0]["stories"][1]["title"] = "Recevoir un reçu par e-mail"
    saved = await client.put(url, json={"title": "t", "epics": epics, "version": saved.json()["version"]})
    third = (await client.post(f"{url}/push", json={"project_key": "DEMO"})).json()
    assert (third["created"], third["updated"], third["unchanged"]) == (2, 1, 3)
    assert jira["DEMO-2"].summary == "Payer par carte bancaire"
    assert third["backlog"]["epics"][0]["stories"][1]["jira"]["key"] == "DEMO-6"
    assert jira["DEMO-7"].parent_key == "DEMO-4"

    other = await client.post(f"{url}/push", json={"project_key": "WEB"})
    assert other.status_code == 409 and "DEMO" in other.json()["error"]["message"]


async def test_push_reports_refusals_and_keeps_what_was_created(client: Client, fakes: Fakes) -> None:
    backlog = await ready_backlog(client, fakes)
    url = f"/api/v1/po/backlogs/{backlog['id']}"
    fakes.jira.refuse = {"Recevoir un reçu", "Compte"}
    report = (await client.post(f"{url}/push", json={"project_key": "DEMO"})).json()
    assert report["created"] == 2 and [e["title"] for e in report["errors"]] == ["Recevoir un reçu", "Compte"]
    # L'epic refusé n'a pas de ticket : ses stories ne sont pas envoyées sans parent.
    assert [d.summary for d in fakes.jira.issues.values()] == ["Paiement", "Payer par carte"]

    fakes.jira.refuse = set()
    only = (await client.post(f"{url}/push", json={"project_key": "DEMO", "epic_id": "e2"})).json()
    assert (only["created"], only["unchanged"], only["errors"]) == (2, 0, [])
    rest = (await client.post(f"{url}/push", json={"project_key": "DEMO"})).json()
    assert (rest["created"], rest["unchanged"]) == (1, 4) and rest["backlog"]["pushed_count"] == 5
    assert (
        await client.post(f"{url}/push", json={"project_key": "DEMO", "epic_id": "absent"})
    ).status_code == 404


async def test_push_needs_epic_and_story_types(client: Client, fakes: Fakes) -> None:
    backlog = await ready_backlog(client, fakes)
    fakes.jira.types = [JiraIssueType(id="1", name="Tâche", level=0)]
    refused = await client.post(f"/api/v1/po/backlogs/{backlog['id']}/push", json={"project_key": "DEMO"})
    assert refused.status_code == 502 and "« Epic »" in refused.json()["error"]["message"]
    assert not fakes.jira.issues
