"""Agent QA : campagne, exigences, affinage, cas de test, retouches, export et envoi vers Xray."""

from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from conftest import Client, make_client
from fakes import Fakes
from spec_api.domain.errors import UpstreamError
from spec_api.domain.runs import RunStatus
from spec_api.infrastructure.xray import XrayCloudClient

API = "/api/v1/qa"

SCENARIO = (
    "@nominal\nScenario: Connexion réussie\n  Given un compte actif\n"
    "  When il se connecte\n  Then le tableau de bord s'affiche"
)


def requirement(number: int, **extra) -> dict:
    return {
        "id": f"EX-{number:03d}",
        "title": f"Exigence {number}",
        "statement": f"Le système applique la règle {number}.",
        "type": "fonctionnelle",
        "priority": "haute",
        "criteria": [],
        "testable": True,
        "note": "",
        "refined": False,
        "source": {
            "doc_id": "d",
            "filename": "spec.md",
            "section_id": "s",
            "section_title": "S",
            "quote": "q",
            "quote_found": True,
        },
        **extra,
    }


def cases_file(requirement_id: str, names: list[str]) -> dict:
    return {
        "requirement_id": requirement_id,
        "requirement_title": "Connexion",
        "feature": {"name": f"{requirement_id} - Connexion", "background": "Given le portail est ouvert"},
        "coverage_points": [
            {"id": "C1", "type": "nominal", "description": "a"},
            {"id": "C2", "type": "erreur", "description": "b"},
        ],
        "hypotheses": [],
        "passages": [],
        "scenarios": [
            {
                "id": f"{requirement_id}-T{n:02d}",
                "name": name,
                "kind": "nominal",
                "outline": False,
                "tags": ["@nominal"],
                "coverage": [f"C{n}"],
                "sources": [],
                "gherkin": f"@nominal\nScenario: {name}\n  Given un contexte\n  When une action\n"
                "  Then un résultat",
                "steps": 3,
                "problems": [],
                "included": True,
                "edited": False,
            }
            for n, name in enumerate(names, 1)
        ],
        "generated_at": "2026-12-23T14:00:00+00:00",
    }


async def upload(
    client: Client, name: str = "spec.md", body: bytes = b"# Spec\n\n## Connexion\n\nLe systeme..."
) -> dict:
    response = await client.put(f"{API}/uploads/document", params={"filename": name}, content=body)
    assert response.status_code == 201, response.text
    return response.json()


async def new_campaign(client: Client, fakes: Fakes, *, context: bool = False, done: bool = True) -> dict:
    spec = await upload(client)
    extra = [await upload(client, "regles.pdf", b"%PDF-1.4 contenu")] if context else []
    response = await client.post(
        f"{API}/campaigns", json={"name": "", "language": "français", "spec": spec, "context": extra}
    )
    assert response.status_code == 201, response.text
    campaign = response.json()
    if done:
        fakes.store.put_json_now(
            f"qa/{campaign['id']}/requirements.json",
            {
                "model": "m",
                "requirements": [
                    requirement(1),
                    requirement(2, type="securite"),
                    requirement(3, testable=False),
                ],
            },
        )
        fakes.store.put_json_now(
            f"qa/{campaign['id']}/ingest.json",
            {"mode": "hybride", "chunks": 2, "readers": {"spec.md": "simple"}, "ocr_documents": []},
        )
        fakes.engine.finish(fakes.engine.started[-1]["id"])
    return campaign


async def test_campaign_starts_extraction_with_its_documents(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes, context=True, done=False)
    assert campaign["name"] == "spec" and campaign["status"] == "queued"
    assert [d["role"] for d in campaign["documents"]] == ["spec", "context"]
    started = fakes.engine.started[-1]
    assert started["kind"] == "qa-extract" and started["campaign_id"] == campaign["id"]
    assert [d["role"] for d in started["documents"]] == ["spec", "context"]
    assert started["documents"][0]["key"].startswith("uploads/") and started["user"] == "admin@example.com"

    fakes.engine.finish(started["id"], RunStatus.FAILED, "boom")
    fakes.store.put_json_now(
        f"qa/{campaign['id']}/error.json", {"message": "Le document est vide.", "hint": ""}
    )
    detail = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()
    assert detail["status"] == "failed" and detail["error"] == "Le document est vide."
    listed = (await client.get(f"{API}/campaigns")).json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == campaign["id"]


async def test_uploads_are_checked(client: Client, fakes: Fakes) -> None:
    bad = await client.put(f"{API}/uploads/document", params={"filename": "tableau.xlsx"}, content=b"x")
    assert bad.status_code == 422 and "Format non pris en charge" in bad.json()["error"]["message"]
    empty = await client.put(f"{API}/uploads/document", params={"filename": "spec.md"}, content=b"")
    assert empty.status_code == 422
    foreign = {"key": "uploads/" + "0" * 32 + "/qa-" + "1" * 32 + ".md", "filename": "spec.md"}
    refused = await client.post(f"{API}/campaigns", json={"spec": foreign})
    assert refused.status_code == 422 and "Document inconnu" in refused.json()["error"]["message"]


async def test_requirements_carry_the_state_of_their_tests(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    fakes.store.put_json_now(
        f"qa/{campaign['id']}/tests/EX-001.json", cases_file("EX-001", ["Cas A", "Cas B"])
    )
    detail = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()
    assert detail["status"] == "completed" and detail["tested_requirements"] == 1 and detail["scenarios"] == 2
    assert detail["summary"] == {
        "requirements": 3,
        "refined": 0,
        "not_testable": 1,
        "by_type": {"fonctionnelle": 2, "securite": 1},
        "model": "m",
        "search_mode": "hybride",
        "passages": 2,
        "situated": 0,
        "extraction_mode": "",
        "extraction_groups": 0,
        "recovered": 0,
        "merged": 0,
        "extraction_fallback": "",
        "readers": {"spec.md": "simple"},
        "chunkers": {},
        "ocr_documents": [],
    }
    listed = (await client.get(f"{API}/campaigns/{campaign['id']}/requirements")).json()
    assert [r["id"] for r in listed] == ["EX-001", "EX-002", "EX-003"]
    assert listed[0]["tests"]["scenarios"] == 2 and listed[0]["tests"]["coverage"]["covered"] == 2
    assert listed[1]["tests"] is None


async def test_generation_takes_a_few_requirements_and_one_job_at_a_time(
    client: Client, fakes: Fakes
) -> None:
    campaign = await new_campaign(client, fakes)
    url = f"{API}/campaigns/{campaign['id']}/generate"
    too_many = await client.post(url, json={"requirement_ids": [f"EX-{n:03d}" for n in range(1, 8)]})
    assert too_many.status_code == 422 and "5 exigences au plus" in too_many.json()["error"]["message"]
    assert (await client.post(url, json={"requirement_ids": ["EX-099"]})).status_code == 404
    assert (await client.post(url, json={"requirement_ids": ["../x"]})).status_code == 422

    started = await client.post(
        url, json={"requirement_ids": ["EX-001", "EX-002", "EX-001"], "instructions": " limites "}
    )
    assert started.status_code == 202 and started.json()["kind"] == "generate"
    payload = fakes.engine.started[-1]
    assert payload["kind"] == "qa-generate" and payload["requirement_ids"] == ["EX-001", "EX-002"]
    assert payload["instructions"] == "limites" and payload["operation_id"] == started.json()["id"]

    busy = await client.post(url, json={"requirement_ids": ["EX-003"]})
    assert busy.status_code == 409
    fakes.engine.finish(payload["id"], RunStatus.FAILED, "x")
    fakes.store.put_json_now(
        f"qa/{campaign['id']}/errors/{payload['operation_id']}.json",
        {"message": "Le modèle n'a pas répondu.", "hint": "Relancez."},
    )
    detail = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()
    assert detail["operations"][0]["status"] == "failed"
    assert detail["operations"][0]["error"] == "Le modèle n'a pas répondu. Relancez."
    assert (await client.post(url, json={"requirement_ids": ["EX-003"]})).status_code == 202


async def test_generation_waits_for_the_requirements(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes, done=False)
    response = await client.post(
        f"{API}/campaigns/{campaign['id']}/generate", json={"requirement_ids": ["EX-001"]}
    )
    assert response.status_code == 409 and "pas encore extraites" in response.json()["error"]["message"]


async def test_context_documents_refine_requirements(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    url = f"{API}/campaigns/{campaign['id']}/refine"
    none = await client.post(url, json={"context": []})
    assert none.status_code == 422 and "au moins un document de contexte" in none.json()["error"]["message"]

    extra = await upload(client, "politique.docx", b"PK contenu")
    started = await client.post(url, json={"context": [extra]})
    assert started.status_code == 202 and started.json()["kind"] == "refine"
    payload = fakes.engine.started[-1]
    assert payload["kind"] == "qa-refine" and [d["role"] for d in payload["documents"]] == ["spec", "context"]

    data = json.loads(fakes.store.objects[f"qa/{campaign['id']}/requirements.json"])
    data["requirements"][0]["refined"] = True
    fakes.store.put_json_now(f"qa/{campaign['id']}/requirements.json", data)
    fakes.engine.finish(payload["id"])
    detail = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()
    assert detail["summary"]["refined"] == 1 and [d["filename"] for d in detail["documents"]] == [
        "spec.md",
        "politique.docx",
    ]
    # Second affinage sans nouveau document : les documents déjà chargés suffisent.
    assert (await client.post(url, json={"context": []})).status_code == 202


async def test_scenarios_are_edited_added_excluded_and_deleted(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    key = f"qa/{campaign['id']}/tests/EX-001.json"
    fakes.store.put_json_now(key, cases_file("EX-001", ["Cas A", "Cas B"]))
    base = f"{API}/campaigns/{campaign['id']}/tests/EX-001/scenarios"

    broken = await client.patch(f"{base}/EX-001-T01", json={"gherkin": "Scenario: x\n  Given a"})
    assert broken.status_code == 422 and "il manque une étape When" in broken.json()["error"]["message"]
    duplicate = await client.patch(
        f"{base}/EX-001-T01", json={"gherkin": SCENARIO.replace("Connexion réussie", "cas b")}
    )
    assert duplicate.status_code == 422 and "porte déjà ce titre" in duplicate.json()["error"]["message"]

    edited = await client.patch(f"{base}/EX-001-T01", json={"gherkin": SCENARIO.replace("  Given", "Given")})
    assert edited.status_code == 200
    first = edited.json()["scenarios"][0]
    assert first["name"] == "Connexion réussie" and first["edited"] and first["gherkin"] == SCENARIO
    assert first["coverage"] == ["C1"]  # la couverture déclarée par l'agent est gardée

    excluded = await client.patch(f"{base}/EX-001-T02", json={"included": False})
    assert excluded.json()["coverage"] == {"total": 2, "covered": 1, "missing": ["C2"]}

    added = await client.post(
        base, json={"gherkin": "@erreur\nScenario: Refus\n  Given a\n  When b\n  Then c"}
    )
    assert added.status_code == 201
    last = added.json()["scenarios"][-1]
    assert last["id"] == "EX-001-T03" and last["kind"] == "erreur" and last["manual"]

    deleted = await client.delete(f"{base}/EX-001-T01")
    assert [s["id"] for s in deleted.json()["scenarios"]] == ["EX-001-T02", "EX-001-T03"]
    assert (await client.delete(f"{base}/EX-001-T01")).status_code == 404
    assert (
        await client.patch(
            f"{API}/campaigns/{campaign['id']}/tests/EX-002/scenarios/EX-002-T01", json={"included": False}
        )
    ).status_code == 404

    # Pendant que l'agent réécrit les cas de cette exigence, on ne les modifie pas.
    await client.post(f"{API}/campaigns/{campaign['id']}/generate", json={"requirement_ids": ["EX-001"]})
    assert (await client.patch(f"{base}/EX-001-T02", json={"included": True})).status_code == 409


async def test_export_holds_one_feature_file_per_requirement(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    assert (await client.get(f"{API}/campaigns/{campaign['id']}/export")).status_code == 404
    data = cases_file("EX-001", ["Cas A", "Cas B"])
    data["scenarios"][1]["included"] = False
    fakes.store.put_json_now(f"qa/{campaign['id']}/tests/EX-001.json", data)
    response = await client.get(f"{API}/campaigns/{campaign['id']}/export")
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.namelist() == ["EX-001-exigence-1.feature"]
    text = archive.read("EX-001-exigence-1.feature").decode()
    assert text.startswith(
        "@EX-001\nFeature: EX-001 - Exigence 1\n  Le système applique la règle 1.\n\n"
        "  Background:\n    Given le portail est ouvert\n"
    )
    assert "Scenario: Cas A" in text and "Cas B" not in text


async def test_push_creates_tests_and_a_test_plan_in_xray(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    url = f"{API}/campaigns/{campaign['id']}/push"
    body = {"project_key": "qa", "plan_summary": "Campagne portail", "create_execution": True}
    assert (await client.get(f"{API}/xray")).json() == {
        "configured": True,
        "jira_url": "https://jira.test",
        "default_project": "",
    }
    nothing = await client.post(url, json=body)
    assert nothing.status_code == 422 and "Aucun cas de test" in nothing.json()["error"]["message"]

    fakes.store.put_json_now(
        f"qa/{campaign['id']}/tests/EX-001.json", cases_file("EX-001", ["Cas A", "Cas B"])
    )
    fakes.store.put_json_now(f"qa/{campaign['id']}/tests/EX-002.json", cases_file("EX-002", ["Cas C"]))
    assert (await client.post(url, json={**body, "project_key": "pas une clé"})).status_code == 422

    pushed = await client.post(url, json=body)
    assert pushed.status_code == 200, pushed.text
    record = pushed.json()
    assert record["project_key"] == "QA" and record["scenarios"] == 3 and record["features"] == 2
    assert len(record["tests"]) == 3 and record["tests"][0]["url"].startswith("https://jira.test/browse/QA-")
    plan = fakes.xray.plans[record["plan"]["id"]]
    assert plan["summary"] == "Campagne portail" and len(plan["tests"]) == 3
    assert plan["executions"] == [record["execution"]["id"]] and not record["warnings"]
    project, files = fakes.xray.imports[-1]
    assert project == "QA" and sorted(files) == ["EX-001-exigence-1.feature", "EX-002-exigence-2.feature"]

    again = await client.post(
        url,
        json={
            "project_key": "QA",
            "plan_summary": "Autre",
            "requirement_ids": ["EX-002"],
            "reuse_plan": True,
        },
    )
    second = again.json()
    assert second["plan_reused"] and second["plan"]["id"] == record["plan"]["id"] and second["scenarios"] == 1
    assert len(fakes.xray.plans[record["plan"]["id"]]["tests"]) == 4 and len(fakes.xray.plans) == 1
    detail = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()
    assert [p["id"] for p in detail["pushes"]] == [record["id"], second["id"]]


async def test_push_keeps_the_created_tests_when_the_plan_fails(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    fakes.store.put_json_now(f"qa/{campaign['id']}/tests/EX-001.json", cases_file("EX-001", ["Cas A"]))
    fakes.xray.fail_plan = True
    record = (
        await client.post(
            f"{API}/campaigns/{campaign['id']}/push", json={"project_key": "QA", "plan_summary": "P"}
        )
    ).json()
    assert (
        len(record["tests"]) == 1 and record["plan"] is None and "Test Plan absent" in record["warnings"][0]
    )
    fakes.xray.enabled = False
    off = await client.post(
        f"{API}/campaigns/{campaign['id']}/push", json={"project_key": "QA", "plan_summary": "P"}
    )
    assert off.status_code == 409 and "XRAY_CLIENT_ID" in off.json()["error"]["message"]


async def test_delete_waits_for_the_agent_and_removes_everything(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes, done=False)
    assert (await client.delete(f"{API}/campaigns/{campaign['id']}")).status_code == 409
    cancelled = await client.post(f"{API}/campaigns/{campaign['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled" and fakes.engine.cancelled
    fakes.store.put_json_now(f"qa/{campaign['id']}/requirements.json", {"requirements": []})
    assert (await client.delete(f"{API}/campaigns/{campaign['id']}")).status_code == 204
    assert not any(key.startswith(("qa/", "uploads/")) for key in fakes.store.objects)
    assert (await client.get(f"{API}/campaigns/{campaign['id']}")).status_code == 404


async def test_member_without_the_app_is_refused(client: Client, app) -> None:  # type: ignore[no-untyped-def]
    created = await client.post(
        "/api/v1/users",
        json={
            "email": "po@example.com",
            "display_name": "Po",
            "password": "Mot-de-passe-membre-1",
            "role": "member",
            "apps": ["specifications"],
        },
    )
    assert created.status_code == 201
    async with make_client(app) as member:
        await member.login("po@example.com", "Mot-de-passe-membre-1")
        assert (await member.get(f"{API}/campaigns")).status_code == 403
        assert (
            await client.patch(f"/api/v1/users/{created.json()['id']}", json={"apps": ["qa"]})
        ).status_code == 200
        assert (await member.get(f"{API}/campaigns")).status_code == 200
        assert (await member.get("/api/v1/runs")).status_code == 403


async def test_activity_stream_replays_the_agent_events(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes)
    fakes.activity.push(campaign["id"], kind="status", scope="prep", message="12 exigences")
    response = await client.get(f"{API}/campaigns/{campaign['id']}/activity", params={"follow": "false"})
    assert (
        response.status_code == 200
        and '"message": "12 exigences"' in response.text
        and "event: end" in response.text
    )


# -- adaptateur Xray Cloud ---------------------------------------------------------------


def xray_client(handler) -> XrayCloudClient:  # type: ignore[no-untyped-def]
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return XrayCloudClient(
        http,
        base_url="https://xray.test/",
        client_id="id",
        client_secret="secret",
        jira_base_url="https://acme.atlassian.net/",
    )


async def test_xray_client_authenticates_imports_and_builds_the_plan() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/v2/authenticate":
            assert json.loads(request.content) == {"client_id": "id", "client_secret": "secret"}
            return httpx.Response(200, json="jeton-1")
        assert request.headers["authorization"] == "Bearer jeton-1"
        if request.url.path == "/api/v2/import/feature":
            assert request.url.params["projectKey"] == "QA" and b'filename="features.zip"' in request.content
            return httpx.Response(
                200,
                json={
                    "errors": [],
                    "updatedOrCreatedTests": [
                        {"id": "1001", "key": "QA-1", "self": "x"},
                        {"id": "1002", "key": "QA-2", "self": "y"},
                    ],
                },
            )
        payload = json.loads(request.content)
        if "createTestPlan" in payload["query"]:
            assert payload["variables"] == {
                "testIssueIds": ["1001", "1002"],
                "jira": {"fields": {"summary": "Plan", "project": {"key": "QA"}}},
            }
            return httpx.Response(
                200,
                json={
                    "data": {
                        "createTestPlan": {
                            "testPlan": {"issueId": "2001", "jira": {"key": "QA-3"}},
                            "warnings": [],
                        }
                    }
                },
            )
        if "createTestExecution" in payload["query"]:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "createTestExecution": {
                            "testExecution": {"issueId": "3001", "jira": '{"key": "QA-4"}'},
                            "warnings": [],
                        }
                    }
                },
            )
        return httpx.Response(200, json={"data": {"ok": True}})

    client = xray_client(handler)
    assert client.enabled and client.browse_url("QA-1") == "https://acme.atlassian.net/browse/QA-1"
    tests = await client.import_features("QA", {"a.feature": "Feature: a\n"})
    assert [(t.id, t.key) for t in tests] == [("1001", "QA-1"), ("1002", "QA-2")]
    plan = await client.create_test_plan("QA", "Plan", [t.id for t in tests])
    execution = await client.create_test_execution("QA", "Exec", ["1001"])
    await client.add_executions_to_plan(plan.id, [execution.id])
    await client.add_tests_to_plan(plan.id, ["1002"])
    assert (plan.id, plan.key, execution.key) == ("2001", "QA-3", "QA-4")
    assert [r.url.path for r in seen].count("/api/v2/authenticate") == 1  # jeton réutilisé
    last = json.loads(seen[-1].content)
    assert "addTestsToTestPlan" in last["query"] and last["variables"] == {
        "issueId": "2001",
        "testIssueIds": ["1002"],
    }


@pytest.mark.parametrize(
    ("responses", "expected"),
    [
        (
            {
                "/api/v2/authenticate": httpx.Response(
                    401, json={"error": "Authentication failed. Invalid client credentials!"}
                )
            },
            "refusé la clé d'API",
        ),
        (
            {"/api/v2/import/feature": httpx.Response(400, json={"error": "Project with key QA not found"})},
            "Project with key QA not found",
        ),
        (
            {
                "/api/v2/import/feature": httpx.Response(
                    200, json={"errors": ["Scenario sans étape"], "updatedOrCreatedTests": []}
                )
            },
            "Scenario sans étape",
        ),
    ],
)
async def test_xray_errors_are_reported_in_plain_words(responses, expected) -> None:  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        return responses.get(request.url.path, httpx.Response(200, json="jeton"))

    with pytest.raises(UpstreamError, match=expected):
        await xray_client(handler).import_features("QA", {"a.feature": "Feature: a\n"})


async def test_xray_graphql_error_and_network_failure() -> None:
    def refuses(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/authenticate":
            return httpx.Response(200, json="jeton")
        return httpx.Response(200, json={"errors": [{"message": "Issue type Test Plan not found"}]})

    with pytest.raises(UpstreamError, match="Issue type Test Plan not found"):
        await xray_client(refuses).create_test_plan("QA", "Plan", ["1"])

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("coupé")

    with pytest.raises(UpstreamError, match="Xray ne répond pas"):
        await xray_client(down).check()
    assert not XrayCloudClient(
        httpx.AsyncClient(), base_url="https://x", client_id="", client_secret=""
    ).enabled


def test_feature_file_names_keep_the_letters_under_their_accents() -> None:
    from spec_api.domain.qa import feature_filename

    assert (
        feature_filename("EX-009", "Rejet des signatures expirées")
        == "EX-009-rejet-des-signatures-expirees.feature"
    )
    assert feature_filename("EX-010", "Où ça ? Début & fin") == "EX-010-ou-ca-debut-fin.feature"
    assert feature_filename("EX-011", "???") == "EX-011.feature"


async def test_summary_tells_how_the_specification_was_read(client: Client, fakes: Fakes) -> None:
    campaign = await new_campaign(client, fakes, done=False)
    prefix = f"qa/{campaign['id']}"
    merged = requirement(1) | {"sources": [{"section_id": "a"}, {"section_id": "b"}], "merged_from": 2}
    fakes.store.put_json_now(
        f"{prefix}/requirements.json",
        {
            "model": "m",
            "extraction": {
                "mode": "map_reduce",
                "groups": 7,
                "passes": 2,
                "recovered": 4,
                "candidates": 3,
                "merged": 1,
                "fallback": "",
            },
            "requirements": [merged, requirement(2)],
        },
    )
    fakes.store.put_json_now(
        f"{prefix}/ingest.json",
        {
            "mode": "lexicale",
            "chunks": 41,
            "situated": 39,
            "readers": {"spec.md": "docling"},
            "chunkers": {"spec.md": "docling"},
            "ocr_documents": ["spec.md"],
        },
    )
    fakes.engine.finish(fakes.engine.started[-1]["id"])
    summary = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()["summary"]
    assert (
        summary["extraction_mode"] == "map_reduce"
        and summary["extraction_groups"] == 7
        and summary["merged"] == 1
    )
    assert (
        summary["recovered"] == 4
        and summary["situated"] == 39
        and summary["chunkers"] == {"spec.md": "docling"}
    )
    assert summary["passages"] == 41 and summary["search_mode"] == "lexicale"
    assert summary["readers"] == {"spec.md": "docling"} and summary["ocr_documents"] == ["spec.md"]
    listed = (await client.get(f"{API}/campaigns/{campaign['id']}/requirements")).json()
    assert listed[0]["merged_from"] == 2 and [s["section_id"] for s in listed[0]["sources"]] == ["a", "b"]


async def test_campaign_from_before_pgvector_still_shows_its_search_mode(
    client: Client, fakes: Fakes
) -> None:
    campaign = await new_campaign(client, fakes, done=False)
    prefix = f"qa/{campaign['id']}"
    fakes.store.put_json_now(f"{prefix}/requirements.json", {"model": "m", "requirements": [requirement(1)]})
    fakes.store.put_json_now(f"{prefix}/index/chunks.json", {"mode": "hybride", "chunks": [{}, {}, {}]})
    fakes.engine.finish(fakes.engine.started[-1]["id"])
    summary = (await client.get(f"{API}/campaigns/{campaign['id']}")).json()["summary"]
    assert (
        summary["search_mode"] == "hybride" and summary["passages"] == 3 and summary["extraction_mode"] == ""
    )


async def test_slides_and_web_pages_are_accepted_other_formats_refused(client: Client, fakes: Fakes) -> None:
    for name in ("diapos.pptx", "page.html", "page.HTM"):
        assert (await upload(client, name, b"contenu"))["filename"] == name
    refused = await client.put(
        f"{API}/uploads/document", params={"filename": "tableur.xlsx"}, content=b"contenu"
    )
    assert refused.status_code == 422 and "PowerPoint" in refused.json()["error"]["message"]
