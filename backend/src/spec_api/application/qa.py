"""Cas d'usage de l'agent QA : charger une spécification, en tirer les exigences, les affiner avec
des documents de contexte, générer les cas de test des exigences choisies, les retoucher, puis
envoyer la campagne dans Jira (Xray)."""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from spec_api.domain.errors import ConflictError, InvalidInputError, NotFoundError, UpstreamError
from spec_api.domain.gherkin import GherkinError, feature_file, parse_scenario
from spec_api.domain.qa import (
    MAX_CONTEXT_DOCUMENTS,
    Campaign,
    DocumentRole,
    Operation,
    OperationKind,
    QaDocument,
    check_campaign_name,
    check_document_filename,
    check_document_id,
    check_instructions,
    check_project_key,
    check_requirement_id,
    check_requirement_ids,
    check_scenario_id,
    check_summary,
    feature_filename,
)
from spec_api.domain.runs import RunStatus, check_language, check_run_id, new_run_id
from spec_api.domain.users import User

from .ports import (
    ActivityFeed,
    ArtifactStore,
    Clock,
    QaCampaignRepository,
    QaOperationRepository,
    TokenService,
    UnitOfWork,
    UserRepository,
    WorkflowEngine,
    XrayGateway,
)
from .runs import UNKNOWN_CAUSE, readable_error, recorded_error

_UPLOAD_KEY = re.compile(r"^uploads/[0-9a-f]{32}/qa-[0-9a-f]{32}\.(md|markdown|txt|docx|pdf)$")
_KIND_TAGS = (
    "nominal",
    "alternatif",
    "limite",
    "erreur",
    "regle",
    "securite",
    "donnees",
    "equivalence",
    "etat",
)
MAX_REFRESH = 20
MAX_SCENARIOS_PER_REQUIREMENT = 60


@dataclass(frozen=True)
class UploadedDocument:
    key: str
    filename: str
    size: int


@dataclass(frozen=True)
class DocumentRef:
    """Document déposé, tel que le formulaire le renvoie : sa clé de dépôt et son nom d'origine."""

    key: str
    filename: str
    size: int = 0


@dataclass(frozen=True)
class CampaignDetail:
    campaign: Campaign
    operations: list[Operation]
    # Exigences qui ont des cas de test, et nombre de cas inclus.
    tested_requirements: int
    scenarios: int


@dataclass(frozen=True)
class XrayStatus:
    configured: bool
    jira_url: str
    default_project: str


def _scenario_tags(gherkin: str) -> list[str]:
    first = gherkin.splitlines()[0] if gherkin else ""
    return first.split() if first.startswith("@") else []


class QaUseCases:
    def __init__(
        self,
        campaigns: QaCampaignRepository,
        operations: QaOperationRepository,
        users: UserRepository,
        engine: WorkflowEngine,
        store: ArtifactStore,
        activity: ActivityFeed,
        xray: XrayGateway,
        tokens: TokenService,
        clock: Clock,
        uow: UnitOfWork,
    ) -> None:
        self._campaigns = campaigns
        self._operations = operations
        self._users = users
        self._engine = engine
        self._store = store
        self._activity = activity
        self._xray = xray
        self._tokens = tokens
        self._clock = clock
        self._uow = uow

    # -- documents --------------------------------------------------------------------

    async def store_upload(self, actor: User, path: Path, filename: str, size: int) -> UploadedDocument:
        name = check_document_filename(filename)
        extension = name.rsplit(".", 1)[-1].lower()
        key = f"uploads/{actor.id}/qa-{self._tokens.new_id()}.{extension}"
        await self._store.upload_file(key, path)
        return UploadedDocument(key=key, filename=name, size=size)

    async def _documents(self, actor: User, refs: list[DocumentRef], role: DocumentRole) -> list[QaDocument]:
        documents = []
        for ref in refs:
            # Seuls les documents déposés par l'utilisateur lui-même : pas de clé S3 arbitraire.
            if not _UPLOAD_KEY.match(ref.key) or not ref.key.startswith(f"uploads/{actor.id}/"):
                raise InvalidInputError("Document inconnu : déposez d'abord le fichier.")
            if not await self._store.exists(ref.key):
                raise InvalidInputError("Document introuvable : déposez à nouveau le fichier.")
            documents.append(
                QaDocument(
                    id=self._tokens.new_id()[:12],
                    key=ref.key,
                    filename=check_document_filename(ref.filename),
                    role=role,
                    size=max(0, ref.size),
                    added_at=self._clock.now(),
                )
            )
        return documents

    # -- campagnes --------------------------------------------------------------------

    async def create(
        self, actor: User, *, name: str, language: str, spec: DocumentRef, context: list[DocumentRef]
    ) -> Campaign:
        language = check_language(language)
        if len(context) > MAX_CONTEXT_DOCUMENTS:
            raise InvalidInputError(f"Trop de documents de contexte (plus de {MAX_CONTEXT_DOCUMENTS}).")
        documents = await self._documents(actor, [spec], DocumentRole.SPEC)
        documents += await self._documents(actor, context, DocumentRole.CONTEXT)
        now = self._clock.now()
        campaign = Campaign(
            id=new_run_id(now),
            name=check_campaign_name(name or re.sub(r"\.[A-Za-z]+$", "", documents[0].filename)),
            language=language,
            status=RunStatus.QUEUED,
            workflow_run_id="",
            error="",
            created_by=actor.id,
            created_at=now,
            documents=documents,
        )
        campaign.workflow_run_id = await self._engine.start_qa_extract(
            campaign_id=campaign.id,
            documents=[d.for_worker() for d in documents],
            language=language,
            user=actor.email,
        )
        await self._campaigns.add(campaign)
        await self._uow.commit()
        return campaign

    async def author_names(self) -> dict[str, str]:
        return {user.id: user.display_name for user in await self._users.all()}

    async def page(self, *, limit: int, offset: int) -> tuple[list[Campaign], int]:
        for campaign in await self._campaigns.list_active(MAX_REFRESH):
            await self._refresh(campaign)
        await self._uow.commit()
        return await self._campaigns.page(limit=limit, offset=offset), await self._campaigns.count()

    async def _load(self, campaign_id: str) -> Campaign:
        campaign = await self._campaigns.get(check_run_id(campaign_id))
        if campaign is None:
            raise NotFoundError("Campagne introuvable.")
        return campaign

    async def _safe_json(self, key: str) -> Any:
        try:
            return await self._store.get_json(key)
        except (UpstreamError, NotFoundError):
            return None

    async def _failure(self, campaign: Campaign, scope: str = "") -> str:
        key = f"{campaign.prefix}/errors/{scope}.json" if scope else f"{campaign.prefix}/error.json"
        return recorded_error(await self._safe_json(key)) or recorded_error(
            await self._activity.failure(campaign.id, scope)
        )

    async def _refresh(self, campaign: Campaign) -> None:
        """Aligne l'extraction sur l'état de sa tâche Hatchet. Sans réponse, l'état connu est gardé."""
        if campaign.status.is_terminal or not campaign.workflow_run_id:
            return
        try:
            state = await self._engine.get_state(campaign.workflow_run_id)
        except UpstreamError:
            return
        campaign.status = state.status
        if state.status.is_terminal:
            campaign.finished_at = self._clock.now()
            campaign.error = ""
            if state.status is RunStatus.FAILED:
                errors = [task.error for task in state.tasks if task.error]
                campaign.error = (
                    await self._failure(campaign)
                    or readable_error(errors[0] if errors else state.error)
                    or UNKNOWN_CAUSE
                )
            if state.status is RunStatus.COMPLETED:
                campaign.summary = await self._summary(campaign)
        await self._campaigns.update(campaign)

    async def _summary(self, campaign: Campaign) -> dict[str, Any] | None:
        data = await self._safe_json(f"{campaign.prefix}/requirements.json")
        if not isinstance(data, dict):
            return campaign.summary
        requirements = [r for r in data.get("requirements") or [] if isinstance(r, dict)]
        by_type: dict[str, int] = {}
        for requirement in requirements:
            kind = str(requirement.get("type") or "fonctionnelle")
            by_type[kind] = by_type.get(kind, 0) + 1
        # Écrit par le worker à chaque ingestion ; `index/chunks.json` : campagnes d'avant pgvector.
        ingest: dict[str, Any] = {}
        stored = await self._safe_json(f"{campaign.prefix}/ingest.json")
        if isinstance(stored, dict):
            ingest = stored
        else:
            legacy = await self._safe_json(f"{campaign.prefix}/index/chunks.json")
            if isinstance(legacy, dict):
                ingest = {"mode": legacy.get("mode"), "chunks": len(legacy.get("chunks") or [])}
        found = data.get("extraction")
        extraction: dict[str, Any] = found if isinstance(found, dict) else {}
        readers = ingest.get("readers")
        chunkers = ingest.get("chunkers")
        scanned = ingest.get("ocr_documents")

        def count(value: object) -> int:
            return value if isinstance(value, int) else 0

        return {
            "requirements": len(requirements),
            "refined": sum(1 for r in requirements if r.get("refined")),
            "not_testable": sum(1 for r in requirements if r.get("testable") is False),
            "by_type": by_type,
            "model": str(data.get("model") or ""),
            "search_mode": str(ingest.get("mode") or ""),
            "passages": count(ingest.get("chunks")),
            "situated": count(ingest.get("situated")),
            "extraction_mode": str(extraction.get("mode") or ""),
            "extraction_groups": count(extraction.get("groups")),
            "recovered": count(extraction.get("recovered")),
            "merged": count(extraction.get("merged")),
            "extraction_fallback": str(extraction.get("fallback") or ""),
            "readers": {str(k): str(v) for k, v in readers.items()} if isinstance(readers, dict) else {},
            "chunkers": {str(k): str(v) for k, v in chunkers.items()} if isinstance(chunkers, dict) else {},
            "ocr_documents": [str(name) for name in scanned] if isinstance(scanned, list) else [],
        }

    async def _refresh_operations(self, campaign: Campaign) -> list[Operation]:
        operations = await self._operations.list_for_campaign(campaign.id)
        refined = False
        for operation in operations:
            if operation.status.is_terminal:
                continue
            try:
                state = await self._engine.get_state(operation.workflow_run_id)
            except UpstreamError:
                continue
            operation.status = state.status
            if state.status.is_terminal:
                operation.finished_at = self._clock.now()
                operation.error = ""
                if state.status is RunStatus.FAILED:
                    errors = [task.error for task in state.tasks if task.error]
                    operation.error = (
                        await self._failure(campaign, operation.id)
                        or readable_error(errors[0] if errors else state.error)
                        or UNKNOWN_CAUSE
                    )
                refined = refined or (
                    operation.kind is OperationKind.REFINE and state.status is RunStatus.COMPLETED
                )
            await self._operations.update(operation)
        if refined:
            campaign.summary = await self._summary(campaign)
            await self._campaigns.update(campaign)
        return operations

    async def get(self, campaign_id: str) -> CampaignDetail:
        campaign = await self._load(campaign_id)
        await self._refresh(campaign)
        operations = await self._refresh_operations(campaign)
        await self._uow.commit()
        tests = await self._all_tests(campaign)
        return CampaignDetail(
            campaign=campaign,
            operations=operations,
            tested_requirements=len(tests),
            scenarios=sum(1 for t in tests for s in t.get("scenarios") or [] if s.get("included", True)),
        )

    async def cancel(self, actor: User, campaign_id: str) -> Campaign:
        campaign = await self._load(campaign_id)
        await self._refresh(campaign)
        if not campaign.status.is_terminal:
            await self._engine.cancel(campaign.workflow_run_id)
            campaign.status = RunStatus.CANCELLED
            campaign.finished_at = self._clock.now()
            await self._campaigns.update(campaign)
        for operation in await self._refresh_operations(campaign):
            if not operation.status.is_terminal:
                await self._engine.cancel(operation.workflow_run_id)
                operation.status = RunStatus.CANCELLED
                operation.finished_at = self._clock.now()
                await self._operations.update(operation)
        await self._uow.commit()
        return campaign

    async def delete(self, actor: User, campaign_id: str) -> None:
        campaign = await self._load(campaign_id)
        await self._refresh(campaign)
        operations = await self._refresh_operations(campaign)
        if not campaign.status.is_terminal or any(not o.status.is_terminal for o in operations):
            raise ConflictError("L'agent travaille encore sur cette campagne : annulez d'abord.")
        await self._store.delete_prefix(f"{campaign.prefix}/")
        for document in campaign.documents:
            await self._store.delete(document.key)
        await self._activity.delete(campaign.id)
        await self._campaigns.delete(campaign.id)
        await self._uow.commit()

    async def activity_feed(self, campaign_id: str) -> ActivityFeed:
        await self._load(campaign_id)
        return self._activity

    # -- étape 1 : exigences et affinage ------------------------------------------------

    async def _ready(self, campaign_id: str) -> tuple[Campaign, list[Operation]]:
        """Campagne dont les exigences sont extraites et sur laquelle l'agent ne travaille pas."""
        campaign = await self._load(campaign_id)
        await self._refresh(campaign)
        operations = await self._refresh_operations(campaign)
        await self._uow.commit()
        if campaign.status is not RunStatus.COMPLETED:
            raise ConflictError("Les exigences de cette campagne ne sont pas encore extraites.")
        if any(not operation.status.is_terminal for operation in operations):
            raise ConflictError("L'agent travaille déjà sur cette campagne : attendez qu'il ait terminé.")
        return campaign, operations

    async def requirements(self, campaign_id: str) -> list[dict[str, Any]]:
        """Exigences de la campagne, chacune avec l'état de ses cas de test."""
        campaign = await self._load(campaign_id)
        data = await self._store.get_json(f"{campaign.prefix}/requirements.json")
        if not isinstance(data, dict):
            return []
        tests = {str(t.get("requirement_id")): t for t in await self._all_tests(campaign)}
        result = []
        for requirement in data.get("requirements") or []:
            found = tests.get(requirement["id"])
            scenarios = (found or {}).get("scenarios") or []
            result.append(
                {
                    **requirement,
                    "tests": {
                        "scenarios": sum(1 for s in scenarios if s.get("included", True)),
                        "coverage": _coverage(found) if found else None,
                        "generated_at": (found or {}).get("generated_at"),
                    }
                    if found
                    else None,
                }
            )
        return result

    async def refine(self, actor: User, campaign_id: str, context: list[DocumentRef]) -> Operation:
        """Ajoute des documents de contexte (facultatif) puis fait affiner les exigences par l'agent."""
        campaign, _ = await self._ready(campaign_id)
        added = await self._documents(actor, context, DocumentRole.CONTEXT)
        if len(campaign.context_documents) + len(added) > MAX_CONTEXT_DOCUMENTS:
            raise InvalidInputError(f"Trop de documents de contexte (plus de {MAX_CONTEXT_DOCUMENTS}).")
        campaign.documents = [*campaign.documents, *added]
        if not campaign.context_documents:
            raise InvalidInputError("Chargez au moins un document de contexte pour affiner les exigences.")
        operation = Operation(
            id=self._tokens.new_id(),
            campaign_id=campaign.id,
            kind=OperationKind.REFINE,
            requirement_ids=[],
            instructions="",
            status=RunStatus.QUEUED,
            workflow_run_id="",
            error="",
            created_by=actor.id,
            created_at=self._clock.now(),
        )
        operation.workflow_run_id = await self._engine.start_qa_refine(
            campaign_id=campaign.id,
            operation_id=operation.id,
            documents=[d.for_worker() for d in campaign.documents],
            language=campaign.language,
            user=actor.email,
        )
        await self._campaigns.update(campaign)
        await self._operations.add(operation)
        await self._uow.commit()
        return operation

    async def document_sections(self, campaign_id: str, document_id: str) -> dict[str, Any]:
        campaign = await self._load(campaign_id)
        document_id = check_document_id(document_id)
        if not any(document.id == document_id for document in campaign.documents):
            raise NotFoundError("Document introuvable dans cette campagne.")
        data = await self._store.get_json(f"{campaign.prefix}/documents/{document_id}/sections.json")
        if not isinstance(data, dict):
            raise NotFoundError("Ce document n'a pas encore été lu par l'agent.")
        return data

    # -- étape 2 : cas de test -----------------------------------------------------------

    async def generate(
        self, actor: User, campaign_id: str, requirement_ids: list[str], instructions: str
    ) -> Operation:
        requirement_ids = check_requirement_ids(requirement_ids)
        instructions = check_instructions(instructions)
        campaign, _ = await self._ready(campaign_id)
        data = await self._store.get_json(f"{campaign.prefix}/requirements.json")
        known = {r["id"] for r in (data or {}).get("requirements") or []} if isinstance(data, dict) else set()
        unknown = [rid for rid in requirement_ids if rid not in known]
        if unknown:
            raise NotFoundError(f"Exigence inconnue : {', '.join(unknown)}.")
        operation = Operation(
            id=self._tokens.new_id(),
            campaign_id=campaign.id,
            kind=OperationKind.GENERATE,
            requirement_ids=requirement_ids,
            instructions=instructions,
            status=RunStatus.QUEUED,
            workflow_run_id="",
            error="",
            created_by=actor.id,
            created_at=self._clock.now(),
        )
        operation.workflow_run_id = await self._engine.start_qa_generate(
            campaign_id=campaign.id,
            operation_id=operation.id,
            requirement_ids=requirement_ids,
            language=campaign.language,
            instructions=instructions,
            user=actor.email,
        )
        await self._operations.add(operation)
        await self._uow.commit()
        return operation

    async def _all_tests(self, campaign: Campaign) -> list[dict[str, Any]]:
        try:
            keys = await self._store.list_keys(f"{campaign.prefix}/tests/")
        except UpstreamError:
            return []
        loaded = await asyncio.gather(
            *(self._safe_json(key) for key in sorted(keys) if key.endswith(".json"))
        )
        return [item for item in loaded if isinstance(item, dict) and item.get("requirement_id")]

    async def tests(self, campaign_id: str) -> list[dict[str, Any]]:
        """Cas de test de la campagne, par exigence, avec la couverture recalculée."""
        campaign = await self._load(campaign_id)
        return [{**item, "coverage": _coverage(item)} for item in await self._all_tests(campaign)]

    async def _editable(self, campaign_id: str, requirement_id: str) -> tuple[Campaign, str, dict[str, Any]]:
        campaign = await self._load(campaign_id)
        requirement_id = check_requirement_id(requirement_id)
        for operation in await self._refresh_operations(campaign):
            if not operation.status.is_terminal and requirement_id in operation.requirement_ids:
                raise ConflictError(
                    "L'agent réécrit les cas de test de cette exigence : attendez qu'il ait terminé."
                )
        key = f"{campaign.prefix}/tests/{requirement_id}.json"
        data = await self._store.get_json(key)
        if not isinstance(data, dict):
            raise NotFoundError("Cette exigence n'a pas encore de cas de test.")
        return campaign, key, data

    async def _save(self, key: str, data: dict[str, Any]) -> dict[str, Any]:
        data["coverage"] = _coverage(data)
        await self._store.put_text(key, json.dumps(data, ensure_ascii=False, indent=2), "application/json")
        return data

    def _check_unique(self, data: dict[str, Any], name: str, except_id: str = "") -> None:
        for scenario in data.get("scenarios") or []:
            if scenario["id"] != except_id and scenario["name"].lower() == name.lower():
                raise InvalidInputError(
                    "Un autre cas de test de cette exigence porte déjà ce titre : "
                    "il sert de résumé dans Jira."
                )

    async def update_scenario(
        self,
        campaign_id: str,
        requirement_id: str,
        scenario_id: str,
        *,
        gherkin: str | None,
        included: bool | None,
    ) -> dict[str, Any]:
        _, key, data = await self._editable(campaign_id, requirement_id)
        scenario_id = check_scenario_id(scenario_id)
        scenario = next((s for s in data.get("scenarios") or [] if s["id"] == scenario_id), None)
        if scenario is None:
            raise NotFoundError("Cas de test introuvable.")
        if gherkin is not None:
            try:
                parsed = parse_scenario(gherkin)
            except GherkinError as exc:
                raise InvalidInputError(str(exc)) from exc
            self._check_unique(data, parsed.name, except_id=scenario_id)
            tags = _scenario_tags(parsed.gherkin)
            scenario.update(
                name=parsed.name,
                gherkin=parsed.gherkin,
                tags=tags,
                kind=next(
                    (t[1:].lower() for t in tags if t[1:].lower() in _KIND_TAGS),
                    scenario.get("kind", "nominal"),
                ),
                outline=parsed.outline,
                steps=parsed.steps,
                problems=[],
                edited=True,
            )
        if included is not None:
            scenario["included"] = included
        return await self._save(key, data)

    async def add_scenario(self, campaign_id: str, requirement_id: str, gherkin: str) -> dict[str, Any]:
        _, key, data = await self._editable(campaign_id, requirement_id)
        scenarios = data.setdefault("scenarios", [])
        if len(scenarios) >= MAX_SCENARIOS_PER_REQUIREMENT:
            raise InvalidInputError("Trop de cas de test pour cette exigence.")
        try:
            parsed = parse_scenario(gherkin)
        except GherkinError as exc:
            raise InvalidInputError(str(exc)) from exc
        self._check_unique(data, parsed.name)
        numbers = [int(s["id"].rsplit("-T", 1)[1]) for s in scenarios]
        tags = _scenario_tags(parsed.gherkin)
        scenarios.append(
            {
                "id": f"{data['requirement_id']}-T{max(numbers, default=0) + 1:02d}",
                "name": parsed.name,
                "kind": next((t[1:].lower() for t in tags if t[1:].lower() in _KIND_TAGS), "nominal"),
                "outline": parsed.outline,
                "tags": tags,
                "coverage": [],
                "sources": [],
                "gherkin": parsed.gherkin,
                "steps": parsed.steps,
                "problems": [],
                "hypothesis": False,
                "included": True,
                "edited": True,
                "manual": True,
            }
        )
        return await self._save(key, data)

    async def delete_scenario(
        self, campaign_id: str, requirement_id: str, scenario_id: str
    ) -> dict[str, Any]:
        _, key, data = await self._editable(campaign_id, requirement_id)
        scenario_id = check_scenario_id(scenario_id)
        kept = [s for s in data.get("scenarios") or [] if s["id"] != scenario_id]
        if len(kept) == len(data.get("scenarios") or []):
            raise NotFoundError("Cas de test introuvable.")
        data["scenarios"] = kept
        return await self._save(key, data)

    # -- export et envoi vers Xray ---------------------------------------------------------

    async def feature_files(
        self, campaign_id: str, requirement_ids: list[str] | None = None
    ) -> tuple[Campaign, dict[str, str], int]:
        """Un fichier `.feature` par exigence, avec ses cas de test inclus. Rend aussi leur nombre."""
        campaign = await self._load(campaign_id)
        data = await self._store.get_json(f"{campaign.prefix}/requirements.json")
        by_id = {r["id"]: r for r in (data or {}).get("requirements") or []} if isinstance(data, dict) else {}
        files: dict[str, str] = {}
        count = 0
        for tests in await self._all_tests(campaign):
            requirement_id = str(tests["requirement_id"])
            if requirement_ids is not None and requirement_id not in requirement_ids:
                continue
            scenarios = [
                s for s in tests.get("scenarios") or [] if s.get("included", True) and not s.get("problems")
            ]
            if not scenarios:
                continue
            requirement = by_id.get(requirement_id) or {}
            title = str(requirement.get("title") or tests.get("requirement_title") or "")
            files[feature_filename(requirement_id, title)] = feature_file(
                f"{requirement_id} - {title}" if title else requirement_id,
                str(requirement.get("statement") or ""),
                [f"@{requirement_id}"],
                str((tests.get("feature") or {}).get("background") or ""),
                [s["gherkin"] for s in scenarios],
            )
            count += len(scenarios)
        return campaign, files, count

    async def export_zip(self, campaign_id: str) -> tuple[Campaign, bytes]:
        campaign, files, _ = await self.feature_files(campaign_id)
        if not files:
            raise NotFoundError("Aucun cas de test à exporter pour l'instant.")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in files.items():
                archive.writestr(name, text)
        return campaign, buffer.getvalue()

    def xray_status(self, default_project: str) -> XrayStatus:
        return XrayStatus(
            configured=self._xray.enabled, jira_url=self._xray.browse_url(""), default_project=default_project
        )

    async def push(
        self,
        actor: User,
        campaign_id: str,
        *,
        project_key: str,
        plan_summary: str,
        requirement_ids: list[str] | None,
        reuse_plan: bool,
        create_execution: bool,
    ) -> dict[str, Any]:
        """Envoie les cas de test inclus dans Xray et les range dans un plan de test.

        Les scénarios deviennent des tests Xray de type Cucumber. `reuse_plan` ajoute les tests au
        plan créé par le dernier envoi dans le même projet au lieu d'en créer un autre.
        """
        if not self._xray.enabled:
            raise ConflictError(
                "Xray n'est pas configuré : renseignez XRAY_CLIENT_ID et XRAY_CLIENT_SECRET "
                "dans le fichier .env."
            )
        project_key = check_project_key(project_key)
        plan_summary = check_summary(plan_summary)
        if requirement_ids is not None:
            requirement_ids = [check_requirement_id(rid) for rid in requirement_ids]
        campaign, files, count = await self.feature_files(campaign_id, requirement_ids)
        if not files:
            raise InvalidInputError("Aucun cas de test à envoyer : générez-en ou réincluez-en d'abord.")
        tests = await self._xray.import_features(project_key, files)
        if not tests:
            raise UpstreamError(
                "Xray n'a créé ni mis à jour aucun test : vérifiez le projet et ses types de ticket."
            )
        test_ids = [test.id for test in tests]
        previous = next(
            (p for p in reversed(campaign.pushes) if p.get("project_key") == project_key and p.get("plan")),
            None,
        )
        record: dict[str, Any] = {
            "id": self._tokens.new_id()[:12],
            "at": self._clock.now().isoformat(),
            "by": actor.id,
            "by_name": actor.display_name,
            "project_key": project_key,
            "scenarios": count,
            "features": len(files),
            "tests": [{"id": t.id, "key": t.key, "url": self._xray.browse_url(t.key)} for t in tests],
            "plan": None,
            "plan_reused": False,
            "execution": None,
            "warnings": [],
        }
        # Les tests sont créés : la suite ne doit plus faire perdre la trace de ce qui existe dans Jira.
        try:
            if reuse_plan and previous:
                await self._xray.add_tests_to_plan(str(previous["plan"]["id"]), test_ids)
                record["plan"], record["plan_reused"] = previous["plan"], True
            else:
                plan = await self._xray.create_test_plan(project_key, plan_summary, test_ids)
                record["plan"] = {
                    "id": plan.id,
                    "key": plan.key,
                    "url": self._xray.browse_url(plan.key),
                    "summary": plan_summary,
                }
            if create_execution:
                execution = await self._xray.create_test_execution(
                    project_key, f"Exécution - {plan_summary}", test_ids
                )
                record["execution"] = {
                    "id": execution.id,
                    "key": execution.key,
                    "url": self._xray.browse_url(execution.key),
                }
                await self._xray.add_executions_to_plan(str(record["plan"]["id"]), [execution.id])
        except UpstreamError as exc:
            record["warnings"].append(exc.message)
        campaign.pushes = [*campaign.pushes, record]
        await self._campaigns.update(campaign)
        await self._uow.commit()
        return record


def _coverage(tests: dict[str, Any] | None) -> dict[str, Any]:
    """Points couverts par au moins un cas de test inclus et valide."""
    points = [str(p.get("id")) for p in (tests or {}).get("coverage_points") or []]
    covered = {
        point
        for scenario in (tests or {}).get("scenarios") or []
        if scenario.get("included", True) and not scenario.get("problems")
        for point in scenario.get("coverage") or []
    }
    missing = [point for point in points if point not in covered]
    return {"total": len(points), "covered": len(points) - len(missing), "missing": missing}
