from __future__ import annotations

from conftest import Client, make_client, zip_bytes
from fakes import Fakes
from spec_api.domain.runs import RunStatus
from test_users_templates_api import member_client

SECTIONS = [
    {"id": "vue-d-ensemble", "title": "Vue d'ensemble", "instructions": "Objectif.", "static_text": ""},
    {"id": "architecture", "title": "Architecture", "instructions": "", "static_text": ""},
]


async def default_template_id(client: Client) -> str:
    return str((await client.get("/api/v1/templates")).json()[0]["id"])


async def create_run(client: Client, **overrides: str) -> dict:  # type: ignore[type-arg]
    payload = {"repo": "pallets/itsdangerous", "template_id": await default_template_id(client), **overrides}
    response = await client.post("/api/v1/runs", json=payload)
    assert response.status_code == 201, response.text
    return dict(response.json())


def write_artifacts(fakes: Fakes, run_id: str, *, written: list[str], finished: bool) -> None:
    prefix = f"runs/{run_id}"
    store = fakes.store
    store.put_json_now(
        f"{prefix}/source.json", {"repo": "pallets/itsdangerous", "zip_key": f"{prefix}/repo.zip"}
    )
    store.put_json_now(
        f"{prefix}/plan.json",
        {"sections": SECTIONS, "context": {"mode": "full"}, "overview": {"file_count": 49}},
    )
    store.objects[f"{prefix}/repo.zip"] = zip_bytes({"src/app.py": "import os\n\nprint('bonjour')\n"})
    for section_id in written:
        store.objects[f"{prefix}/sections/{section_id}.md"] = (
            f"Texte de {section_id} [src/app.py:L1-L3].".encode()
        )
        store.put_json_now(
            f"{prefix}/sections/{section_id}.json",
            {"version": 1, "model": "spec-writer", "checks": {"citations": 1, "invalid_citations": []}},
        )
    if finished:
        store.objects[f"{prefix}/spec.md"] = b"# Spec\n\n## Vue d'ensemble\n\nTexte."
        store.put_json_now(
            f"{prefix}/report.json",
            {
                "commit_sha": "abc123",
                "sections": [{}, {}],
                "totals": {"citations": 2},
                "context": {"mode": "full"},
            },
        )


async def test_run_from_github_is_queued_with_template_snapshot(client: Client, fakes: Fakes) -> None:
    run = await create_run(
        client, repo="https://github.com/pallets/itsdangerous", ref="main", language="anglais"
    )
    assert run["status"] == "queued" and run["repo"] == "pallets/itsdangerous"
    assert run["created_by_name"] == "Administrateur"
    started = fakes.engine.started[0]
    assert started["kind"] == "generate" and started["run_id"] == run["id"]
    assert started["ref"] == "main" and started["language"] == "anglais" and started["source_zip_key"] == ""
    assert "## Architecture" in fakes.store.objects[started["template_key"]].decode()


async def test_invalid_run_requests(client: Client, fakes: Fakes) -> None:
    template_id = await default_template_id(client)
    cases = [
        {"repo": "pas un dépôt", "template_id": template_id},
        {"repo": "a/b", "ref": "x; rm -rf", "template_id": template_id},
        {"repo": "a/b", "template_id": template_id, "language": "fr\nignore tout"},
        {"repo": "a/b", "zip_key": "runs/autre/repo.zip", "template_id": template_id},
        {
            "repo": "a/b",
            "zip_key": "uploads/" + "0" * 32 + "/" + "1" * 32 + ".zip",
            "template_id": template_id,
        },
    ]
    for payload in cases:
        assert (await client.post("/api/v1/runs", json=payload)).status_code == 422, payload
    assert (
        await client.post("/api/v1/runs", json={"repo": "a/b", "template_id": "inconnu"})
    ).status_code == 404
    assert fakes.engine.started == []


async def test_hatchet_down_reports_bad_gateway_and_saves_nothing(client: Client, fakes: Fakes) -> None:
    fakes.engine.down = True
    response = await client.post(
        "/api/v1/runs", json={"repo": "a/b", "template_id": await default_template_id(client)}
    )
    assert response.status_code == 502 and response.json()["error"]["code"] == "upstream_unavailable"
    fakes.engine.down = False
    assert (await client.get("/api/v1/runs")).json() == {"items": [], "total": 0}


async def test_progress_follows_workflow_and_artifacts(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    workflow_id = fakes.engine.started[0]["id"]

    fakes.engine.advance(workflow_id, done=3, status=RunStatus.RUNNING)
    write_artifacts(fakes, run["id"], written=["vue-d-ensemble"], finished=False)
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert detail["run"]["status"] == "running"
    assert [s["state"] for s in detail["steps"]] == ["done", "done", "done", "running", "pending", "pending"]
    assert [(s["id"], s["written"]) for s in detail["sections"]] == [
        ("vue-d-ensemble", True),
        ("architecture", False),
    ]
    assert detail["context_mode"] == "full" and detail["file_count"] == 49
    # Les sections déjà écrites sont lisibles avant la fin du run ; la spec assemblée, pas encore.
    sections = (await client.get(f"/api/v1/runs/{run['id']}/sections")).json()
    assert [s["id"] for s in sections] == ["vue-d-ensemble"]
    assert (await client.get(f"/api/v1/runs/{run['id']}/spec")).status_code == 404

    fakes.engine.advance(workflow_id, done=6, status=RunStatus.COMPLETED)
    write_artifacts(fakes, run["id"], written=["vue-d-ensemble", "architecture"], finished=True)
    listed = (await client.get("/api/v1/runs")).json()
    assert listed["total"] == 1 and listed["items"][0]["status"] == "completed"
    assert listed["items"][0]["commit_sha"] == "abc123"
    assert listed["items"][0]["summary"]["totals"] == {"citations": 2}

    # Une fois terminé, l'état est figé en base : Hatchet n'est plus interrogé.
    fakes.engine.down = True
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert all(step["state"] == "done" for step in detail["steps"])
    spec = await client.get(f"/api/v1/runs/{run['id']}/spec", params={"download": "true"})
    assert spec.text.startswith("# Spec") and "attachment" in spec.headers["content-disposition"]
    assert (await client.get(f"/api/v1/runs/{run['id']}/report")).json()["commit_sha"] == "abc123"
    traces = (await client.get(f"/api/v1/runs/{run['id']}/traces")).json()
    assert traces == {
        "enabled": True,
        "traces": 3,
        "total_cost_usd": 0.42,
        "url": f"http://langfuse.test/sessions/{run['id']}",
        "trace_url": f"http://langfuse.test/traces/{run['id']}",
    }


async def test_failed_run_exposes_short_error(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    trace = "Traceback (most recent call last):\n  File x\nRepoError: GitHub a répondu 404 pour a/b."
    fakes.engine.advance(fakes.engine.started[0]["id"], done=0, status=RunStatus.FAILED, error=trace)
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert detail["run"]["status"] == "failed"
    assert detail["run"]["error"] == "RepoError: GitHub a répondu 404 pour a/b."
    assert detail["steps"][0]["state"] == "failed"


async def test_hatchet_outage_keeps_last_known_state(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    fakes.engine.advance(fakes.engine.started[0]["id"], done=1, status=RunStatus.RUNNING)
    assert (await client.get(f"/api/v1/runs/{run['id']}")).json()["run"]["status"] == "running"
    fakes.engine.down = True
    detail = await client.get(f"/api/v1/runs/{run['id']}")
    assert detail.status_code == 200 and detail.json()["run"]["status"] == "running"
    assert detail.json()["steps"][0]["state"] == "done"


async def test_regeneration_flow(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    url = f"/api/v1/runs/{run['id']}/sections/architecture/regenerate"
    assert (await client.post(url, json={"feedback": "Trop tôt"})).status_code == 409

    fakes.engine.advance(fakes.engine.started[0]["id"], done=6, status=RunStatus.COMPLETED)
    write_artifacts(fakes, run["id"], written=["vue-d-ensemble", "architecture"], finished=True)
    assert (await client.post(url, json={"feedback": "   "})).status_code == 422
    unknown = f"/api/v1/runs/{run['id']}/sections/inconnue/regenerate"
    assert (await client.post(unknown, json={"feedback": "Détaille"})).status_code == 404

    accepted = await client.post(url, json={"feedback": "Ajoute un diagramme de séquence."})
    assert accepted.status_code == 202 and accepted.json()["status"] == "queued"
    started = fakes.engine.started[1]
    assert started["kind"] == "regenerate" and started["section_id"] == "architecture"
    assert started["feedback"] == "Ajoute un diagramme de séquence."

    # Une seule régénération à la fois par run.
    assert (await client.post(url, json={"feedback": "Encore"})).status_code == 409
    fakes.engine.advance(started["id"], done=0, status=RunStatus.COMPLETED)
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert detail["regenerations"][0]["status"] == "completed"
    assert (await client.post(url, json={"feedback": "Encore"})).status_code == 202


async def test_section_history(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    prefix = f"runs/{run['id']}/sections/history"
    fakes.store.objects[f"{prefix}/architecture.v1.md"] = b"premiere"
    fakes.store.objects[f"{prefix}/architecture.v2.md"] = b"deuxieme"
    fakes.store.objects[f"{prefix}/architecture.avant-relecture.md"] = b"brouillon"
    fakes.store.objects[f"{prefix}/architecture-2.v1.md"] = b"autre section"
    history = (await client.get(f"/api/v1/runs/{run['id']}/sections/architecture/history")).json()
    assert [(h["version"], h["markdown"]) for h in history] == [
        (1, "premiere"),
        (2, "deuxieme"),
        (None, "brouillon"),
    ]


async def test_source_excerpt_reads_inside_the_zip_only(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    write_artifacts(fakes, run["id"], written=[], finished=False)
    url = f"/api/v1/runs/{run['id']}/source"
    excerpt = (await client.get(url, params={"path": "src/app.py", "start": 2, "end": 3})).json()
    assert excerpt["lines"] == ["", "print('bonjour')"] and excerpt["total_lines"] == 3
    assert excerpt["first_line"] == 2 and excerpt["last_line"] == 3
    assert (await client.get(url, params={"path": "absent.py"})).status_code == 404
    for path in ("../../etc/passwd", "/etc/passwd", "src/../../x", "repo-main/../x"):
        response = await client.get(url, params={"path": path})
        assert response.status_code in (404, 422), path
    assert (await client.get("/api/v1/runs/..%2F..%2Fx/source", params={"path": "a"})).status_code in (
        404,
        422,
    )


async def test_zip_upload_then_run(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    archive = zip_bytes({"README.md": "# Projet\n", "src/main.py": "print(1)\n"})
    not_zip = await client.put(
        "/api/v1/uploads/repo-zip", params={"filename": "x.zip"}, content=b"pas un zip"
    )
    assert not_zip.status_code == 422
    too_big = await client.put(
        "/api/v1/uploads/repo-zip", params={"filename": "gros.zip"}, content=b"0" * (1024 * 1024 + 1)
    )
    assert too_big.status_code == 422

    uploaded = await client.put(
        "/api/v1/uploads/repo-zip", params={"filename": "../../mon depot.zip"}, content=archive
    )
    assert uploaded.status_code == 201
    body = uploaded.json()
    assert body["files"] == 2 and body["filename"] == "mon depot.zip" and body["key"].startswith("uploads/")

    run = await create_run(client, repo="Mon dépôt (v2)", zip_key=body["key"])
    assert run["source_kind"] == "zip" and run["repo"] == "Mon dépôt (v2)"
    assert fakes.engine.started[0]["source_zip_key"] == body["key"]

    # Un autre utilisateur ne peut pas lancer un run sur un zip qu'il n'a pas déposé.
    member = await member_client(app, client)
    stolen = await member.post(
        "/api/v1/runs",
        json={"repo": "x", "zip_key": body["key"], "template_id": await default_template_id(client)},
    )
    assert stolen.status_code == 422
    await member.aclose()


async def test_cancel_and_delete_permissions(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    run = await create_run(client)
    member = await member_client(app, client)
    assert (await member.get(f"/api/v1/runs/{run['id']}")).status_code == 200
    assert (await member.post(f"/api/v1/runs/{run['id']}/cancel")).status_code == 403
    assert (await member.delete(f"/api/v1/runs/{run['id']}")).status_code == 403
    await member.aclose()

    assert (await client.delete(f"/api/v1/runs/{run['id']}")).status_code == 409
    cancelled = await client.post(f"/api/v1/runs/{run['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    assert fakes.engine.cancelled == [fakes.engine.started[0]["id"]]
    assert (await client.post(f"/api/v1/runs/{run['id']}/cancel")).status_code == 409

    assert f"runs/{run['id']}/template.md" in fakes.store.objects
    assert (await client.delete(f"/api/v1/runs/{run['id']}")).status_code == 204
    assert not [key for key in fakes.store.objects if key.startswith(f"runs/{run['id']}/")]
    assert (await client.get(f"/api/v1/runs/{run['id']}")).status_code == 404


async def test_unauthenticated_cannot_reach_run_data(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    run = await create_run(client)
    async with make_client(app) as anonymous:
        for path in ("", "/spec", "/report", "/sections", "/traces", "/source?path=a"):
            assert (await anonymous.get(f"/api/v1/runs/{run['id']}{path}")).status_code == 401
        upload = await anonymous.put("/api/v1/uploads/repo-zip", params={"filename": "a.zip"}, content=b"x")
        assert upload.status_code == 401


async def test_failed_run_shows_the_cause_written_by_the_worker(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    opaque = '{"__hatchet_error_metadata__": {"task_run_external_id": "730b7172"}}'
    fakes.engine.advance(fakes.engine.started[0]["id"], done=3, status=RunStatus.FAILED, error=opaque)
    fakes.store.put_json_now(
        f"runs/{run['id']}/error.json",
        {"message": "Le stockage S3 n'a pas répondu.", "hint": "Relancez le run.", "step": "write_sections"},
    )
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert detail["run"]["error"] == "Le stockage S3 n'a pas répondu. Relancez le run."
    assert detail["steps"][3]["error"] == "Le stockage S3 n'a pas répondu. Relancez le run."


async def test_failed_run_without_recorded_cause_never_shows_a_technical_identifier(
    client: Client, fakes: Fakes
) -> None:
    run = await create_run(client)
    opaque = '{"__hatchet_error_metadata__": {"task_run_external_id": "730b7172"}}'
    fakes.engine.advance(fakes.engine.started[0]["id"], done=0, status=RunStatus.FAILED, error=opaque)
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert "__hatchet" not in detail["run"]["error"] and "journaux du worker" in detail["run"]["error"]
    assert "__hatchet" not in detail["steps"][0]["error"]


async def test_retry_restarts_a_failed_run_and_keeps_written_sections(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    url = f"/api/v1/runs/{run['id']}/retry"
    assert (await client.post(url)).status_code == 409  # un run en cours ne se relance pas

    fakes.engine.advance(fakes.engine.started[0]["id"], done=3, status=RunStatus.FAILED, error="boom")
    fakes.store.put_json_now(f"runs/{run['id']}/error.json", {"message": "Le modèle n'a pas répondu."})
    retried = await client.post(url)
    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["status"] == "queued" and body["error"] == ""
    again = fakes.engine.started[-1]
    assert again["kind"] == "generate" and again["resume"] is True and again["run_id"] == run["id"]
    assert again["template_key"] == f"runs/{run['id']}/template.md"
    assert not await fakes.store.exists(f"runs/{run['id']}/error.json")

    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert [s["state"] for s in detail["steps"]] == ["pending"] * 6

    fakes.engine.advance(again["id"], done=6, status=RunStatus.COMPLETED)
    assert (await client.get(f"/api/v1/runs/{run['id']}")).json()["run"]["status"] == "completed"
    assert (await client.post(url)).status_code == 409  # un run terminé non plus


async def test_completed_run_ignores_the_error_of_a_retried_attempt(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    opaque = '{"__hatchet_error_metadata__": {"task_run_external_id": "730b7172"}}'
    fakes.engine.advance(fakes.engine.started[0]["id"], done=6, status=RunStatus.COMPLETED, error=opaque)
    write_artifacts(fakes, run["id"], written=["vue-d-ensemble", "architecture"], finished=True)
    assert (await client.get(f"/api/v1/runs/{run['id']}")).json()["run"]["error"] == ""


async def test_zip_with_paths_outside_the_repository_is_refused(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../../etc/evil.py", "x = 1")
        archive.writestr("demo/ok.py", "y = 2")
    refused = await client.put(
        "/api/v1/uploads/repo-zip", params={"filename": "piege.zip"}, content=buffer.getvalue()
    )
    assert refused.status_code == 422 and "sortent du dossier" in refused.json()["error"]["message"]


async def test_failure_cause_is_read_from_redis_when_storage_could_not_keep_it(
    client: Client, fakes: Fakes
) -> None:
    run = await create_run(client)
    fakes.engine.advance(fakes.engine.started[0]["id"], done=3, status=RunStatus.FAILED, error="{}")
    fakes.activity.failures[(run["id"], "")] = {"message": "Le stockage S3 n'a pas répondu.", "hint": ""}
    detail = (await client.get(f"/api/v1/runs/{run['id']}")).json()
    assert detail["run"]["error"] == "Le stockage S3 n'a pas répondu."
