"""Chat d'affinage : envoi d'un message, tour en attente, conversation lue sur S3."""

from __future__ import annotations

from conftest import Client
from fakes import Fakes
from spec_api.domain.runs import RunStatus
from test_runs_api import create_run, write_artifacts


async def finished_run(client: Client, fakes: Fakes) -> dict:  # type: ignore[type-arg]
    run = await create_run(client)
    fakes.engine.advance(fakes.engine.started[0]["id"], done=6, status=RunStatus.COMPLETED)
    write_artifacts(fakes, run["id"], written=["vue-d-ensemble", "architecture"], finished=True)
    return run


async def test_chat_needs_a_finished_run(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    url = f"/api/v1/runs/{run['id']}/chat"
    assert (await client.get(url)).json() == {"messages": [], "pending_turn": ""}
    assert (await client.post(url, json={"message": "Où est le port ?"})).status_code == 409
    assert (await client.get("/api/v1/runs/20200101-000000-abcdef/chat")).status_code == 404


async def test_chat_turn_flow(client: Client, fakes: Fakes) -> None:
    run = await finished_run(client, fakes)
    url = f"/api/v1/runs/{run['id']}/chat"
    assert (await client.post(url, json={"message": "   "})).status_code == 422
    assert (await client.post(url, json={"message": "x" * 4001})).status_code == 422

    sent = await client.post(url, json={"message": "  Détaille l'architecture  "})
    assert sent.status_code == 202
    body = sent.json()
    turn = body["pending_turn"]
    assert turn and [(m["role"], m["text"]) for m in body["messages"]] == [
        ("user", "Détaille l'architecture")
    ]
    started = fakes.engine.started[-1]
    assert started["kind"] == "chat" and started["run_id"] == run["id"]
    assert started["turn_id"] == turn and started["message"] == "Détaille l'architecture"
    assert started["author"] == body["messages"][0]["author"] != ""

    # Un seul tour à la fois, et pas de régénération pendant que l'agent peut modifier la spec.
    assert (await client.post(url, json={"message": "Encore"})).status_code == 409
    regenerate = f"/api/v1/runs/{run['id']}/sections/architecture/regenerate"
    assert (await client.post(regenerate, json={"feedback": "Détaille"})).status_code == 409

    # Le worker écrit la conversation : le tour n'est plus en attente.
    fakes.store.put_json_now(
        f"runs/{run['id']}/chat/history.json",
        {
            "messages": [
                {
                    "id": f"{turn}-u",
                    "turn_id": turn,
                    "role": "user",
                    "text": "Détaille l'architecture",
                    "author": "A",
                    "at": "t",
                },
                {
                    "id": f"{turn}-a",
                    "turn_id": turn,
                    "role": "assistant",
                    "text": "C'est fait [src/app.py:L1-L3].",
                    "status": "done",
                    "at": "t",
                    "actions": [
                        {"name": "search_code", "input": {"pattern": "port"}, "ok": True},
                        "invalide",
                    ],
                    "changed_sections": [
                        {"id": "architecture", "title": "Architecture", "version": 2, "how": "rewrite"}
                    ],
                    "usage": {"inputTokens": 10},
                },
            ]
        },
    )
    chat = (await client.get(url)).json()
    assert chat["pending_turn"] == ""
    answer = chat["messages"][1]
    assert answer["role"] == "assistant" and answer["status"] == "done" and answer["error"] == ""
    assert answer["actions"] == [{"name": "search_code", "input": {"pattern": "port"}, "ok": True}]
    assert answer["changed_sections"][0] == {
        "id": "architecture",
        "title": "Architecture",
        "version": 2,
        "how": "rewrite",
    }
    assert "usage" not in answer
    assert f"runs/{run['id']}/chat/pending.json" not in fakes.store.objects
    assert (await client.post(url, json={"message": "Merci, et les tests ?"})).status_code == 202


async def test_chat_turn_lost_by_the_worker_is_recorded_as_failed(client: Client, fakes: Fakes) -> None:
    run = await finished_run(client, fakes)
    url = f"/api/v1/runs/{run['id']}/chat"
    turn = (await client.post(url, json={"message": "Où est le port ?"})).json()["pending_turn"]
    workflow = fakes.engine.started[-1]["id"]

    # Hatchet injoignable : on ne conclut rien, le tour reste en attente.
    fakes.engine.down = True
    assert (await client.get(url)).json()["pending_turn"] == turn
    fakes.engine.down = False

    fakes.engine.advance(
        workflow, done=0, status=RunStatus.FAILED, error="Traceback\nRuntimeError: worker arrêté"
    )
    chat = (await client.get(url)).json()
    assert chat["pending_turn"] == ""
    assert [(m["role"], m["status"]) for m in chat["messages"]] == [("user", "done"), ("assistant", "failed")]
    assert chat["messages"][1]["error"] == "RuntimeError: worker arrêté"
    # L'échec est consigné : il reste visible à la lecture suivante.
    assert len((await client.get(url)).json()["messages"]) == 2


async def test_chat_is_blocked_during_a_regeneration(client: Client, fakes: Fakes) -> None:
    run = await finished_run(client, fakes)
    regenerate = f"/api/v1/runs/{run['id']}/sections/architecture/regenerate"
    assert (await client.post(regenerate, json={"feedback": "Détaille"})).status_code == 202
    assert (
        await client.post(f"/api/v1/runs/{run['id']}/chat", json={"message": "Bonjour"})
    ).status_code == 409


async def test_chat_requires_authentication_and_csrf(client: Client, fakes: Fakes) -> None:
    run = await finished_run(client, fakes)
    url = f"/api/v1/runs/{run['id']}/chat"
    token, client.csrf = client.csrf, ""
    assert (await client.post(url, json={"message": "Bonjour"})).status_code == 403
    client.csrf = token
    client.cookies.clear()
    assert (await client.get(url)).status_code == 401


async def test_chat_accepts_comments_on_highlighted_passages(client: Client, fakes: Fakes) -> None:
    run = await finished_run(client, fakes)
    url = f"/api/v1/runs/{run['id']}/chat"
    note = {
        "section_id": "architecture",
        "quote": "  le worker lit S3  ",
        "comment": "Précise le format.",
        "prefix": "x" * 150,
        "suffix": "y" * 150,
    }
    # Ni message ni commentaire, section inconnue, trop de commentaires : refusés.
    assert (await client.post(url, json={"message": ""})).status_code == 422
    assert (
        await client.post(url, json={"comments": [{**note, "section_id": "inconnue"}]})
    ).status_code == 422
    assert (await client.post(url, json={"comments": [note] * 11})).status_code == 422

    sent = await client.post(url, json={"comments": [note]})
    assert sent.status_code == 202
    message = sent.json()["messages"][0]
    assert message["text"] == ""
    assert message["comments"] == [
        {"section_id": "architecture", "quote": "le worker lit S3", "comment": "Précise le format."}
    ]
    started = fakes.engine.started[-1]["comments"]
    assert started[0]["quote"] == "le worker lit S3"
    assert len(started[0]["prefix"]) == 80 and len(started[0]["suffix"]) == 80
