"""Adaptateur Jira Cloud (API REST v3, authentification par e-mail et jeton d'API).

Le compte et son jeton viennent de l'environnement (`JIRA_BASE_URL`, `JIRA_EMAIL`,
`JIRA_API_TOKEN`) : ils ne sont ni stockés en base ni renvoyés au navigateur. Tous les tickets
sont créés au nom de ce compte.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from spec_api.domain.jira import (
    IssueDraft,
    IssueRef,
    JiraAccount,
    JiraError,
    JiraIssueGoneError,
    JiraIssueType,
    JiraNotConfiguredError,
    JiraProject,
)

TIMEOUT_S = 20.0
MAX_RETRIES = 3
MAX_RETRY_WAIT_S = 10.0
MAX_PROJECTS = 500

# -- Markdown -> Atlassian Document Format ---------------------------------------------

_INLINE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_ORDERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")


def _inline(text: str) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            nodes.append({"type": "text", "text": part[2:-2], "marks": [{"type": "strong"}]})
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            nodes.append({"type": "text", "text": part[1:-1], "marks": [{"type": "code"}]})
        else:
            nodes.append({"type": "text", "text": part})
    return nodes


def _paragraph(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": _inline(text)}


def markdown_to_adf(markdown: str) -> dict[str, Any]:
    """Document ADF d'un Markdown simple : titres, paragraphes, listes, gras et code en ligne.

    Jira Cloud (API v3) n'accepte les descriptions que dans ce format. Ce qui n'est pas reconnu
    reste du texte : rien n'est perdu.
    """
    content: list[dict[str, Any]] = []
    paragraph: list[str] = []
    items: list[dict[str, Any]] = []
    list_type = ""

    def flush_paragraph() -> None:
        if paragraph:
            content.append(_paragraph(" ".join(paragraph)))
            paragraph.clear()

    def flush_list() -> None:
        nonlocal list_type
        if items:
            content.append({"type": list_type, "content": list(items)})
            items.clear()
        list_type = ""

    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            flush_paragraph()
            flush_list()
            continue
        heading = _HEADING.match(line)
        bullet = _BULLET.match(line)
        ordered = _ORDERED.match(line)
        if heading:
            flush_paragraph()
            flush_list()
            content.append(
                {
                    "type": "heading",
                    "attrs": {"level": len(heading.group(1))},
                    "content": _inline(heading.group(2).strip()) or [{"type": "text", "text": " "}],
                }
            )
        elif bullet or ordered:
            flush_paragraph()
            wanted = "bulletList" if bullet else "orderedList"
            if list_type and list_type != wanted:
                flush_list()
            list_type = wanted
            match = bullet or ordered
            text = match.group(1).strip() if match else ""
            if text:
                items.append({"type": "listItem", "content": [_paragraph(text)]})
        else:
            flush_list()
            paragraph.append(line.strip())
    flush_paragraph()
    flush_list()
    return {"type": "doc", "version": 1, "content": content}


# -- client ----------------------------------------------------------------------------


def _error_text(response: httpx.Response) -> str:
    """Messages d'erreur de Jira (`errorMessages` et `errors` par champ), en une phrase courte."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    parts = [str(m) for m in body.get("errorMessages") or [] if m]
    errors = body.get("errors")
    if isinstance(errors, dict):
        parts += [f"{field} : {message}" for field, message in errors.items()]
    return " ; ".join(parts)[:400]


class JiraCloudClient:
    def __init__(self, http: httpx.AsyncClient, *, base_url: str, email: str, api_token: str) -> None:
        self._http = http
        self._base = base_url.strip().rstrip("/")
        self._auth = httpx.BasicAuth(email.strip(), api_token.strip())
        self._configured = bool(self._base and email.strip() and api_token.strip())

    @property
    def enabled(self) -> bool:
        return self._configured

    @property
    def base_url(self) -> str:
        return self._base

    def browse_url(self, key: str) -> str:
        return f"{self._base}/browse/{key}" if self._base else ""

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if not self._configured:
            raise JiraNotConfiguredError(
                "Jira n'est pas configuré : renseignez JIRA_BASE_URL, JIRA_EMAIL et JIRA_API_TOKEN, "
                "puis redémarrez l'API."
            )
        if not self._base.startswith(("https://", "http://")):
            raise JiraNotConfiguredError("JIRA_BASE_URL doit commencer par https://.")
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = await self._http.request(
                    method,
                    f"{self._base}{path}",
                    auth=self._auth,
                    timeout=TIMEOUT_S,
                    headers={"Accept": "application/json"},
                    **kwargs,
                )
            except httpx.HTTPError as exc:
                raise JiraError(
                    f"Jira ne répond pas ({type(exc).__name__}). Vérifiez JIRA_BASE_URL."
                ) from exc
            if response.status_code != 429 or attempt == MAX_RETRIES:
                return response
            # Débit dépassé : Jira indique combien de temps attendre.
            try:
                wait = float(response.headers.get("Retry-After", "1"))
            except ValueError:
                wait = 1.0
            await asyncio.sleep(min(max(wait, 0.5), MAX_RETRY_WAIT_S))
        raise JiraError("Jira ne répond pas.")  # pragma: no cover - la boucle renvoie toujours

    def _fail(self, response: httpx.Response, action: str) -> JiraError:
        detail = _error_text(response)
        more = f" {detail}" if detail else ""
        status = response.status_code
        if status == 401:
            return JiraError(
                "Jira a refusé les identifiants : vérifiez JIRA_EMAIL et JIRA_API_TOKEN (un jeton expire)."
            )
        if status == 403:
            return JiraError(f"Le compte Jira n'a pas le droit de {action}.{more}")
        if status == 429:
            return JiraError("Jira limite le débit des requêtes. Réessayez dans une minute.")
        if status == 404:
            return JiraError(f"Jira ne trouve pas ce qu'il faut pour {action}.{more}")
        return JiraError(f"Jira a refusé de {action} (HTTP {status}).{more}")

    async def _json(self, method: str, path: str, action: str, **kwargs: Any) -> Any:
        response = await self._request(method, path, **kwargs)
        if response.status_code >= 400:
            raise self._fail(response, action)
        try:
            return response.json()
        except ValueError as exc:
            raise JiraError("Réponse inattendue de Jira. Vérifiez JIRA_BASE_URL.") from exc

    async def myself(self) -> JiraAccount:
        data = await self._json("GET", "/rest/api/3/myself", "lire le compte")
        if not isinstance(data, dict):
            raise JiraError("Réponse inattendue de Jira. Vérifiez JIRA_BASE_URL.")
        return JiraAccount(
            display_name=str(data.get("displayName") or ""), email=str(data.get("emailAddress") or "")
        )

    async def projects(self) -> list[JiraProject]:
        projects: list[JiraProject] = []
        start = 0
        while len(projects) < MAX_PROJECTS:
            page = await self._json(
                "GET",
                "/rest/api/3/project/search",
                "lister les projets",
                params={"startAt": start, "maxResults": 50, "orderBy": "name"},
            )
            values = page.get("values") if isinstance(page, dict) else None
            if not isinstance(values, list) or not values:
                break
            projects += [
                JiraProject(key=str(item.get("key") or ""), name=str(item.get("name") or ""))
                for item in values
                if isinstance(item, dict) and item.get("key")
            ]
            if page.get("isLast", True):
                break
            start += len(values)
        return projects

    async def issue_types(self, project_key: str) -> list[JiraIssueType]:
        data = await self._json(
            "GET",
            f"/rest/api/3/issue/createmeta/{project_key}/issuetypes",
            f"lire les types de ticket du projet {project_key}",
            params={"maxResults": 100},
        )
        raw = (data.get("issueTypes") or data.get("values") or []) if isinstance(data, dict) else []
        types: list[JiraIssueType] = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            subtask = bool(item.get("subtask"))
            level = item.get("hierarchyLevel")
            types.append(
                JiraIssueType(
                    id=str(item["id"]),
                    name=str(item.get("name") or ""),
                    level=int(level) if isinstance(level, int) else (-1 if subtask else 0),
                    subtask=subtask,
                )
            )
        return types

    def _fields(self, draft: IssueDraft, *, creating: bool) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "summary": draft.summary[:255],
            "description": markdown_to_adf(draft.description),
            "labels": list(draft.labels),
        }
        if draft.parent_key:
            # À la mise à jour aussi : une story déplacée d'un epic à l'autre suit dans Jira.
            fields["parent"] = {"key": draft.parent_key}
        if creating:
            fields["project"] = {"key": draft.project_key}
            fields["issuetype"] = {"id": draft.issue_type_id}
        return fields

    async def create_issue(self, draft: IssueDraft) -> IssueRef:
        data = await self._json(
            "POST",
            "/rest/api/3/issue",
            f"créer le ticket « {draft.summary[:60]} »",
            json={"fields": self._fields(draft, creating=True)},
        )
        key = str(data.get("key") or "") if isinstance(data, dict) else ""
        if not key:
            raise JiraError("Jira n'a pas renvoyé la clé du ticket créé.")
        return IssueRef(key=key, url=self.browse_url(key))

    async def update_issue(self, key: str, draft: IssueDraft) -> IssueRef:
        response = await self._request(
            "PUT", f"/rest/api/3/issue/{key}", json={"fields": self._fields(draft, creating=False)}
        )
        if response.status_code == 404:
            raise JiraIssueGoneError(f"Le ticket {key} n'existe plus dans Jira.")
        if response.status_code >= 400:
            raise self._fail(response, f"mettre à jour le ticket {key}")
        return IssueRef(key=key, url=self.browse_url(key))
