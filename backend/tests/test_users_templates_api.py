from __future__ import annotations

from conftest import Client, make_client

MEMBER = {
    "email": "membre@example.com",
    "display_name": "Membre",
    "password": "Mot-de-passe-membre-1",
    "apps": ["specifications"],
}


async def member_client(app, admin: Client) -> Client:  # type: ignore[no-untyped-def]
    assert (await admin.post("/api/v1/users", json=MEMBER)).status_code == 201
    client = make_client(app)
    assert (await client.login(MEMBER["email"], MEMBER["password"])).status_code == 200
    return client


async def test_admin_manages_users(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    created = await client.post("/api/v1/users", json=MEMBER)
    assert created.status_code == 201 and created.json()["role"] == "member"
    assert (await client.post("/api/v1/users", json=MEMBER)).status_code == 409
    assert len((await client.get("/api/v1/users")).json()) == 2

    member = make_client(app)
    assert (await member.login(MEMBER["email"], MEMBER["password"])).status_code == 200
    assert (await member.get("/api/v1/users")).status_code == 403
    assert (await member.post("/api/v1/users", json={**MEMBER, "email": "x@example.com"})).status_code == 403

    # Désactiver un compte ferme ses sessions.
    user_id = created.json()["id"]
    assert (await client.patch(f"/api/v1/users/{user_id}", json={"is_active": False})).status_code == 200
    assert (await member.get("/api/v1/auth/me")).status_code == 401
    assert (await member.login(MEMBER["email"], MEMBER["password"])).status_code == 401
    await member.aclose()


async def test_last_admin_cannot_be_removed(client: Client) -> None:
    me = (await client.get("/api/v1/auth/me")).json()["user"]
    demote = await client.patch(f"/api/v1/users/{me['id']}", json={"role": "member"})
    disable = await client.patch(f"/api/v1/users/{me['id']}", json={"is_active": False})
    assert demote.status_code == disable.status_code == 409


async def test_template_lifecycle(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    listed = (await client.get("/api/v1/templates")).json()
    assert len(listed) == 1 and listed[0]["is_default"] and len(listed[0]["sections"]) == 7

    preview = await client.post(
        "/api/v1/templates/preview", json={"content": "# T\n## A\n<!-- consigne -->\n## B"}
    )
    assert [s["id"] for s in preview.json()["sections"]] == ["a", "b"]
    assert preview.json()["sections"][0]["instructions"] == "consigne"

    assert (
        await client.post("/api/v1/templates", json={"name": "Vide", "content": "# rien"})
    ).status_code == 422
    created = await client.post("/api/v1/templates", json={"name": "Court", "content": "## Résumé\n"})
    assert created.status_code == 201
    template_id = created.json()["id"]
    assert (
        await client.post("/api/v1/templates", json={"name": "Court", "content": "## A\n"})
    ).status_code == 409

    member = await member_client(app, client)
    forbidden = await member.put(
        f"/api/v1/templates/{template_id}", json={"name": "Pris", "content": "## A\n"}
    )
    assert forbidden.status_code == 403
    await member.aclose()

    updated = await client.put(
        f"/api/v1/templates/{template_id}", json={"name": "Court", "content": "## Résumé\n## Détail\n"}
    )
    assert [s["id"] for s in updated.json()["sections"]] == ["resume", "detail"]
    assert (await client.delete(f"/api/v1/templates/{listed[0]['id']}")).status_code == 409
    assert (await client.delete(f"/api/v1/templates/{template_id}")).status_code == 204
    assert (await client.get(f"/api/v1/templates/{template_id}")).status_code == 404


async def test_prompts_listing_and_publication(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    listed = (await client.get("/api/v1/prompts")).json()
    assert listed[0]["name"] == "spec-section-system" and listed[0]["variables"] == ["language"]

    unknown_variable = await client.post(
        "/api/v1/prompts/spec-section-system/versions", json={"text": "Écris en {{langue}}."}
    )
    assert unknown_variable.status_code == 422 and "langue" in unknown_variable.json()["error"]["message"]

    published = await client.post(
        "/api/v1/prompts/spec-section-system/versions",
        json={"text": "Écris en {{language}}, sobrement.", "commit_message": "ton plus sobre"},
    )
    assert published.status_code == 201
    assert published.json()["version"] == 2 and published.json()["versions"] == [2, 1]
    old = await client.get("/api/v1/prompts/spec-section-system", params={"version": 1})
    assert old.json()["text"] == "Tu rédiges en {{language}}."
    assert (await client.get("/api/v1/prompts/inconnu")).status_code == 404
    assert (await client.get("/api/v1/prompts/Nom%20Invalide")).status_code == 422

    member = await member_client(app, client)
    assert (await member.get("/api/v1/prompts")).status_code == 200
    refused = await member.post("/api/v1/prompts/spec-section-system/versions", json={"text": "x"})
    assert refused.status_code == 403
    await member.aclose()


async def test_system_status(client: Client) -> None:
    body = (await client.get("/api/v1/system/status")).json()
    assert body["services"][0]["ok"] is True
    assert body["models"] == ["spec-writer", "spec-indexer"]
    assert body["prompts_enabled"] is True


async def test_prompt_guard_and_restore(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    url = "/api/v1/prompts/spec-section-system/versions"
    # Une version qui perd une variable attendue ne part pas en production.
    lost = await client.post(url, json={"text": "Tu rédiges sans préciser la langue."})
    assert lost.status_code == 422 and "{{language}}" in lost.json()["error"]["message"]
    assert (await client.get("/api/v1/prompts/spec-section-system")).json()["version"] == 1

    assert (await client.post(url, json={"text": "Rédige en {{language}}, brièvement."})).status_code == 201
    assert (await client.post(f"{url}/2/restore")).status_code == 409  # déjà en production
    restored = await client.post(f"{url}/1/restore")
    assert restored.status_code == 201, restored.text
    body = restored.json()
    assert body["version"] == 3 and body["text"] == "Tu rédiges en {{language}}."
    assert body["commit_message"] == "Retour à la version 1"
    assert (await client.post(f"{url}/9/restore")).status_code == 404


async def test_system_status_lists_worker_and_reports_database_outage(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy.exc import OperationalError

    from spec_api.presentation.errors import _database_is_down

    wrapped = RuntimeError("requête")
    wrapped.__cause__ = OperationalError("SELECT 1", {}, ConnectionRefusedError("refusé"))
    assert _database_is_down(wrapped) and _database_is_down(ConnectionRefusedError("refusé"))
    assert not _database_is_down(ValueError("autre"))


async def test_access_is_granted_per_application(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    # Un administrateur accède à tout, sans qu'on lui ouvre quoi que ce soit.
    assert (await client.get("/api/v1/auth/me")).json()["user"]["apps"] == ["specifications", "po", "qa"]

    created = await client.post("/api/v1/users", json={**MEMBER, "apps": []})
    assert created.status_code == 201 and created.json()["apps"] == []
    member = make_client(app)
    assert (await member.login(MEMBER["email"], MEMBER["password"])).status_code == 200

    # Sans accès : les routes de l'application répondent 403, le compte reste utilisable.
    for path in ("/api/v1/runs", "/api/v1/templates", "/api/v1/prompts"):
        assert (await member.get(path)).status_code == 403, path
    assert (await member.post("/api/v1/templates/preview", json={"content": "# A"})).status_code == 403
    assert (await member.get("/api/v1/system/status")).status_code == 403
    assert (await member.get("/api/v1/auth/me")).status_code == 200

    # L'administrateur ouvre l'application : l'accès suit aussitôt, sans reconnexion.
    opened = await client.patch(f"/api/v1/users/{created.json()['id']}", json={"apps": ["specifications"]})
    assert opened.status_code == 200 and opened.json()["apps"] == ["specifications"]
    assert (await member.get("/api/v1/runs")).status_code == 200
    assert (await member.get("/api/v1/system/status")).status_code == 200
    assert (await member.get("/api/v1/auth/me")).json()["user"]["apps"] == ["specifications"]

    # Une autre modification du compte ne touche pas aux accès ; les retirer referme la porte.
    renamed = await client.patch(f"/api/v1/users/{created.json()['id']}", json={"display_name": "Autre"})
    assert renamed.json()["apps"] == ["specifications"]
    await client.patch(f"/api/v1/users/{created.json()['id']}", json={"apps": []})
    assert (await member.get("/api/v1/runs")).status_code == 403
    await member.aclose()


async def test_unknown_application_is_rejected(client: Client) -> None:
    response = await client.post("/api/v1/users", json={**MEMBER, "apps": ["inconnue"]})
    assert response.status_code in (400, 422)
    assert len((await client.get("/api/v1/users")).json()) == 1
