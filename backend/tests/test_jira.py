from __future__ import annotations

import json

import httpx
import pytest

from conftest import Client, make_client
from fakes import Fakes
from spec_api.domain.errors import InvalidInputError
from spec_api.domain.jira import (
    IssueDraft,
    JiraError,
    JiraIssueGoneError,
    JiraIssueType,
    JiraNotConfiguredError,
    check_project_key,
    pick_epic_type,
    pick_story_type,
)
from spec_api.infrastructure import jira as jira_module
from spec_api.infrastructure.jira import JiraCloudClient, markdown_to_adf

BASE = "https://exemple.atlassian.net"


def client_for(handler) -> tuple[JiraCloudClient, list[httpx.Request]]:  # type: ignore[no-untyped-def]
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return JiraCloudClient(http, base_url=BASE + "/", email="po@example.com", api_token="jeton"), seen


def test_markdown_becomes_an_atlassian_document() -> None:
    doc = markdown_to_adf(
        "## Critères\n\n- Le **total** est `juste`\n- Deuxième\n\n1. Un\n2. Deux\n\nTexte\nsuite"
    )
    kinds = [node["type"] for node in doc["content"]]
    assert doc["type"] == "doc" and doc["version"] == 1
    assert kinds == ["heading", "bulletList", "orderedList", "paragraph"]
    first_item = doc["content"][1]["content"][0]["content"][0]["content"]
    assert {"type": "text", "text": "total", "marks": [{"type": "strong"}]} in first_item
    assert {"type": "text", "text": "juste", "marks": [{"type": "code"}]} in first_item
    assert doc["content"][3]["content"][0]["text"] == "Texte suite"
    assert markdown_to_adf("")["content"] == []


def test_issue_types_are_picked_by_level_whatever_their_name() -> None:
    types = [
        JiraIssueType(id="1", name="Épopée", level=1),
        JiraIssueType(id="2", name="Bug", level=0),
        JiraIssueType(id="3", name="Récit", level=0),
        JiraIssueType(id="4", name="Sous-tâche", level=-1, subtask=True),
    ]
    assert pick_epic_type(types).id == "1"  # type: ignore[union-attr]
    assert pick_story_type(types).id == "3"  # type: ignore[union-attr]
    assert pick_story_type(types[:2]).id == "2"  # type: ignore[union-attr]
    assert pick_epic_type(types[1:]) is None
    assert check_project_key(" demo ") == "DEMO"
    with pytest.raises(InvalidInputError):
        check_project_key("../x")


async def test_create_issue_sends_basic_auth_parent_and_adf() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"id": "1", "key": "DEMO-7"})

    jira, seen = client_for(handler)
    draft = IssueDraft("DEMO", "10001", "Payer en ligne", "- un critère", parent_key="DEMO-1", labels=("po",))
    ref = await jira.create_issue(draft)
    assert ref.key == "DEMO-7" and ref.url == f"{BASE}/browse/DEMO-7"
    request = seen[0]
    assert str(request.url) == f"{BASE}/rest/api/3/issue"
    assert request.headers["authorization"].startswith("Basic ")
    fields = json.loads(request.content)["fields"]
    assert fields["project"] == {"key": "DEMO"} and fields["issuetype"] == {"id": "10001"}
    assert fields["parent"] == {"key": "DEMO-1"} and fields["labels"] == ["po"]
    assert fields["description"]["content"][0]["type"] == "bulletList"


async def test_update_keeps_project_and_type_and_reports_a_deleted_issue() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404 if request.url.path.endswith("DEMO-9") else 204)

    jira, seen = client_for(handler)
    draft = IssueDraft("DEMO", "10001", "Titre", "texte", parent_key="DEMO-1")
    assert (await jira.update_issue("DEMO-2", draft)).key == "DEMO-2"
    assert set(json.loads(seen[0].content)["fields"]) == {"summary", "description", "labels", "parent"}
    with pytest.raises(JiraIssueGoneError):
        await jira.update_issue("DEMO-9", draft)


async def test_errors_are_readable_and_rate_limits_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(jira_module.asyncio, "sleep", no_sleep)
    answers = iter(
        [
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, json={"displayName": "Fares", "emailAddress": "f@example.com"}),
            httpx.Response(401),
            httpx.Response(400, json={"errorMessages": [], "errors": {"parent": "hiérarchie invalide"}}),
        ]
    )
    jira, seen = client_for(lambda request: next(answers))
    assert (await jira.myself()).display_name == "Fares" and len(seen) == 2
    with pytest.raises(JiraError, match="identifiants"):
        await jira.myself()
    with pytest.raises(JiraError, match="parent : hiérarchie invalide"):
        await jira.create_issue(IssueDraft("DEMO", "1", "x"))


async def test_projects_are_paged_and_issue_types_keep_their_level() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/project/search"):
            first = request.url.params["startAt"] == "0"
            values = [{"key": "A", "name": "Alpha"}] if first else [{"key": "B", "name": "Bêta"}]
            return httpx.Response(200, json={"values": values, "isLast": not first})
        return httpx.Response(
            200,
            json={
                "issueTypes": [
                    {"id": "1", "name": "Epic", "hierarchyLevel": 1, "subtask": False},
                    {"id": "2", "name": "Subtask", "subtask": True},
                ]
            },
        )

    jira, _ = client_for(handler)
    assert [p.key for p in await jira.projects()] == ["A", "B"]
    assert [(t.id, t.level) for t in await jira.issue_types("A")] == [("1", 1), ("2", -1)]


async def test_unconfigured_jira_makes_no_request() -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    jira = JiraCloudClient(http, base_url="", email="", api_token="")
    assert not jira.enabled
    with pytest.raises(JiraNotConfiguredError):
        await jira.projects()


async def test_status_and_projects_routes(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    status = (await client.get("/api/v1/jira/status")).json()
    assert status["connected"] and status["account"] == "Compte de service"
    assert "token" not in json.dumps(status).lower()
    assert [p["key"] for p in (await client.get("/api/v1/jira/projects")).json()] == ["DEMO", "WEB"]

    fakes.jira.error = JiraError("Jira a refusé les identifiants.")
    status = (await client.get("/api/v1/jira/status")).json()
    assert status["configured"] and not status["connected"] and "identifiants" in status["error"]
    refused = await client.get("/api/v1/jira/projects")
    assert refused.status_code == 502 and refused.json()["error"]["code"] == "jira_error"

    fakes.jira.error, fakes.jira.enabled = None, False
    assert (await client.get("/api/v1/jira/status")).json()["configured"] is False
    async with make_client(app) as anonymous:
        assert (await anonymous.get("/api/v1/jira/status")).status_code == 401
