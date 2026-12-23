"""Adaptateur Xray Cloud : import des scénarios Gherkin, plan de test, exécution de test.

Xray Cloud a sa propre API, distincte de celle de Jira, et ses propres identifiants (une clé
d'API créée dans Jira : Applications > Xray > Clés d'API) :

- `POST /api/v2/authenticate` échange `client_id` / `client_secret` contre un jeton ;
- `POST /api/v2/import/feature?projectKey=…` reçoit un zip de fichiers `.feature` : chaque
  scénario devient un test de type Cucumber (ou met à jour le test du même titre) ;
- `/api/v2/graphql` crée le plan de test et l'exécution, et y rattache les tests.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any

import httpx

from spec_api.application.ports import XrayIssue
from spec_api.domain.errors import UpstreamError

TOKEN_LIFETIME_S = 20 * 60  # le jeton Xray vit 24 h ; on le renouvelle bien avant
TIMEOUT_S = 120

_CREATE_PLAN = """mutation($testIssueIds: [String], $jira: JSON!) {
  createTestPlan(testIssueIds: $testIssueIds, jira: $jira) {
    testPlan { issueId jira(fields: ["key"]) }
    warnings
  }
}"""
_CREATE_EXECUTION = """mutation($testIssueIds: [String], $jira: JSON!) {
  createTestExecution(testIssueIds: $testIssueIds, jira: $jira) {
    testExecution { issueId jira(fields: ["key"]) }
    warnings
  }
}"""
_ADD_TESTS = """mutation($issueId: String!, $testIssueIds: [String]!) {
  addTestsToTestPlan(issueId: $issueId, testIssueIds: $testIssueIds) { addedTests warning }
}"""
_ADD_EXECUTIONS = """mutation($issueId: String!, $testExecIssueIds: [String]!) {
  addTestExecutionsToTestPlan(issueId: $issueId, testExecIssueIds: $testExecIssueIds) {
    addedTestExecutions
    warning
  }
}"""


def _reason(response: httpx.Response) -> str:
    """Message d'erreur renvoyé par Xray, ramené à une ligne."""
    try:
        body = response.json()
    except ValueError:
        return " ".join(response.text.split())[:300]
    if isinstance(body, dict):
        text = body.get("error") or body.get("message") or body.get("errors") or body
        return " ".join((text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)).split())[
            :300
        ]
    return " ".join(str(body).split())[:300]


class XrayCloudClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        base_url: str,
        client_id: str,
        client_secret: str,
        jira_base_url: str = "",
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self._jira = jira_base_url.rstrip("/")
        self._token = ""
        self._token_at = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self._base and self._client_id and self._client_secret)

    def browse_url(self, key: str) -> str:
        if not self._jira:
            return ""
        return f"{self._jira}/browse/{key}" if key else self._jira

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._http.request(method, f"{self._base}{path}", timeout=TIMEOUT_S, **kwargs)
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Xray ne répond pas ({type(exc).__name__}).") from exc

    async def _bearer(self) -> dict[str, str]:
        if not self._token or time.monotonic() - self._token_at > TOKEN_LIFETIME_S:
            response = await self._request(
                "POST",
                "/api/v2/authenticate",
                json={"client_id": self._client_id, "client_secret": self._client_secret},
            )
            if response.status_code in (400, 401, 403):
                raise UpstreamError(
                    "Xray a refusé la clé d'API : vérifiez XRAY_CLIENT_ID et XRAY_CLIENT_SECRET "
                    f"({_reason(response)})."
                )
            if response.status_code != 200:
                raise UpstreamError(f"Authentification Xray impossible (HTTP {response.status_code}).")
            token = (
                response.json()
                if response.headers.get("content-type", "").startswith("application/json")
                else response.text
            )
            self._token = str(token).strip().strip('"')
            self._token_at = time.monotonic()
        return {"Authorization": f"Bearer {self._token}"}

    async def check(self) -> None:
        self._token = ""
        await self._bearer()

    async def import_features(self, project_key: str, files: dict[str, str]) -> list[XrayIssue]:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in files.items():
                archive.writestr(name, text)
        response = await self._request(
            "POST",
            "/api/v2/import/feature",
            params={"projectKey": project_key},
            headers=await self._bearer(),
            files={"file": ("features.zip", buffer.getvalue(), "application/zip")},
        )
        if response.status_code != 200:
            raise UpstreamError(
                f"Xray a refusé l'import des scénarios dans le projet {project_key} "
                f"(HTTP {response.status_code}) : {_reason(response)}"
            )
        body = response.json()
        errors = body.get("errors") if isinstance(body, dict) else None
        created = (
            (body.get("updatedOrCreatedTests") or body.get("updatedOrCreatedIssues") or [])
            if isinstance(body, dict)
            else []
        )
        tests = [
            XrayIssue(id=str(item["id"]), key=str(item["key"]))
            for item in created
            if isinstance(item, dict) and item.get("id") and item.get("key")
        ]
        if errors and not tests:
            raise UpstreamError(
                f"Xray a refusé les scénarios : {' '.join(json.dumps(errors, ensure_ascii=False).split())[:280]}"  # noqa: E501
            )
        return tests

    async def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        response = await self._request(
            "POST",
            "/api/v2/graphql",
            headers=await self._bearer(),
            json={"query": query, "variables": variables},
        )
        if response.status_code != 200:
            raise UpstreamError(
                f"Xray a refusé la requête (HTTP {response.status_code}) : {_reason(response)}"
            )
        body = response.json()
        if body.get("errors"):
            first = body["errors"][0]
            message = first.get("message") if isinstance(first, dict) else str(first)
            raise UpstreamError(f"Xray a refusé la requête : {' '.join(str(message).split())[:300]}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise UpstreamError("Réponse inattendue de Xray.")
        return data

    @staticmethod
    def _issue(node: Any) -> XrayIssue:
        if not isinstance(node, dict) or not node.get("issueId"):
            raise UpstreamError("Xray n'a pas renvoyé le ticket créé.")
        jira = node.get("jira")
        if isinstance(jira, str):
            try:
                jira = json.loads(jira)
            except ValueError:
                jira = {}
        return XrayIssue(id=str(node["issueId"]), key=str((jira or {}).get("key") or ""))

    async def create_test_plan(self, project_key: str, summary: str, test_ids: list[str]) -> XrayIssue:
        jira = {"fields": {"summary": summary, "project": {"key": project_key}}}
        data = await self._graphql(_CREATE_PLAN, {"testIssueIds": test_ids, "jira": jira})
        return self._issue((data.get("createTestPlan") or {}).get("testPlan"))

    async def add_tests_to_plan(self, plan_id: str, test_ids: list[str]) -> None:
        await self._graphql(_ADD_TESTS, {"issueId": plan_id, "testIssueIds": test_ids})

    async def create_test_execution(self, project_key: str, summary: str, test_ids: list[str]) -> XrayIssue:
        jira = {"fields": {"summary": summary, "project": {"key": project_key}}}
        data = await self._graphql(_CREATE_EXECUTION, {"testIssueIds": test_ids, "jira": jira})
        return self._issue((data.get("createTestExecution") or {}).get("testExecution"))

    async def add_executions_to_plan(self, plan_id: str, execution_ids: list[str]) -> None:
        await self._graphql(_ADD_EXECUTIONS, {"issueId": plan_id, "testExecIssueIds": execution_ids})
