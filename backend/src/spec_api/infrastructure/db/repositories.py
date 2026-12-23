"""Adaptateurs Postgres des dépôts du domaine."""

from __future__ import annotations

import copy
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from spec_api.domain.po import Backlog, BacklogStatus
from spec_api.domain.qa import Campaign, Operation, OperationKind, QaDocument
from spec_api.domain.runs import Regeneration, Run, RunStatus, SourceKind, Step
from spec_api.domain.templates import Template
from spec_api.domain.users import Role, Session, User

from .models import (
    PoBacklogRow,
    QaCampaignRow,
    QaOperationRow,
    RegenerationRow,
    RunRow,
    SessionRow,
    TemplateRow,
    UserRow,
)


class SqlUnitOfWork:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def commit(self) -> None:
        await self._session.commit()


# -- comptes --------------------------------------------------------------------


def _user(row: UserRow) -> User:
    return User(
        id=row.id,
        email=row.email,
        display_name=row.display_name,
        role=Role(row.role),
        password_hash=row.password_hash,
        is_active=row.is_active,
        created_at=row.created_at,
        apps=tuple(row.apps or ()),
    )


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: str) -> User | None:
        row = await self._session.get(UserRow, user_id)
        return _user(row) if row else None

    async def get_by_email(self, email: str) -> User | None:
        row = await self._session.scalar(select(UserRow).where(UserRow.email == email))
        return _user(row) if row else None

    async def all(self) -> list[User]:
        rows = await self._session.scalars(select(UserRow).order_by(UserRow.created_at))
        return [_user(row) for row in rows]

    async def count(self) -> int:
        return int(await self._session.scalar(select(func.count()).select_from(UserRow)) or 0)

    async def count_active_admins(self) -> int:
        query = (
            select(func.count())
            .select_from(UserRow)
            .where(UserRow.role == Role.ADMIN.value, UserRow.is_active.is_(True))
        )
        return int(await self._session.scalar(query) or 0)

    async def add(self, user: User) -> None:
        self._session.add(
            UserRow(
                id=user.id,
                email=user.email,
                display_name=user.display_name,
                role=user.role.value,
                password_hash=user.password_hash,
                is_active=user.is_active,
                created_at=user.created_at,
                apps=list(user.apps),
            )
        )
        await self._session.flush()

    async def update(self, user: User) -> None:
        await self._session.execute(
            update(UserRow)
            .where(UserRow.id == user.id)
            .values(
                display_name=user.display_name,
                role=user.role.value,
                password_hash=user.password_hash,
                is_active=user.is_active,
                apps=list(user.apps),
            )
        )


def _session(row: SessionRow) -> Session:
    return Session(
        id=row.id,
        user_id=row.user_id,
        token_hash=row.token_hash,
        csrf_token=row.csrf_token,
        created_at=row.created_at,
        expires_at=row.expires_at,
        last_seen_at=row.last_seen_at,
        ip=row.ip,
        user_agent=row.user_agent,
    )


class SqlSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        row = await self._session.scalar(select(SessionRow).where(SessionRow.token_hash == token_hash))
        return _session(row) if row else None

    async def add(self, session: Session) -> None:
        self._session.add(
            SessionRow(
                id=session.id,
                user_id=session.user_id,
                token_hash=session.token_hash,
                csrf_token=session.csrf_token,
                created_at=session.created_at,
                expires_at=session.expires_at,
                last_seen_at=session.last_seen_at,
                ip=session.ip,
                user_agent=session.user_agent,
            )
        )
        await self._session.flush()

    async def touch(self, session_id: str, now: datetime) -> None:
        await self._session.execute(
            update(SessionRow).where(SessionRow.id == session_id).values(last_seen_at=now)
        )

    async def delete(self, session_id: str) -> None:
        await self._session.execute(delete(SessionRow).where(SessionRow.id == session_id))

    async def delete_for_user(self, user_id: str, except_session_id: str | None = None) -> None:
        query = delete(SessionRow).where(SessionRow.user_id == user_id)
        if except_session_id:
            query = query.where(SessionRow.id != except_session_id)
        await self._session.execute(query)

    async def delete_expired(self, now: datetime) -> None:
        await self._session.execute(delete(SessionRow).where(SessionRow.expires_at < now))


# -- templates --------------------------------------------------------------------


def _template(row: TemplateRow) -> Template:
    return Template(
        id=row.id,
        name=row.name,
        description=row.description,
        content=row.content,
        is_default=row.is_default,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlTemplateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, template_id: str) -> Template | None:
        row = await self._session.get(TemplateRow, template_id)
        return _template(row) if row else None

    async def get_by_name(self, name: str) -> Template | None:
        row = await self._session.scalar(select(TemplateRow).where(TemplateRow.name == name))
        return _template(row) if row else None

    async def all(self) -> list[Template]:
        rows = await self._session.scalars(
            select(TemplateRow).order_by(TemplateRow.is_default.desc(), TemplateRow.name)
        )
        return [_template(row) for row in rows]

    async def add(self, template: Template) -> None:
        self._session.add(
            TemplateRow(
                id=template.id,
                name=template.name,
                description=template.description,
                content=template.content,
                is_default=template.is_default,
                created_by=template.created_by,
                created_at=template.created_at,
                updated_at=template.updated_at,
            )
        )
        await self._session.flush()

    async def update(self, template: Template) -> None:
        await self._session.execute(
            update(TemplateRow)
            .where(TemplateRow.id == template.id)
            .values(
                name=template.name,
                description=template.description,
                content=template.content,
                updated_at=template.updated_at,
            )
        )

    async def delete(self, template_id: str) -> None:
        await self._session.execute(delete(TemplateRow).where(TemplateRow.id == template_id))


# -- runs -------------------------------------------------------------------------


def _run(row: RunRow) -> Run:
    return Run(
        id=row.id,
        repo=row.repo,
        ref=row.ref,
        source_kind=SourceKind(row.source_kind),
        source_zip_key=row.source_zip_key,
        template_id=row.template_id,
        template_name=row.template_name,
        language=row.language,
        status=RunStatus(row.status),
        workflow_run_id=row.workflow_run_id,
        error=row.error,
        created_by=row.created_by,
        created_at=row.created_at,
        finished_at=row.finished_at,
        commit_sha=row.commit_sha,
        summary=row.summary,
        steps=[Step.from_dict(item) for item in row.steps or []],
    )


def _run_values(run: Run) -> dict[str, object]:
    return {
        "status": run.status.value,
        "workflow_run_id": run.workflow_run_id,
        "error": run.error,
        "finished_at": run.finished_at,
        "commit_sha": run.commit_sha,
        "summary": run.summary,
        "steps": [step.to_dict() for step in run.steps],
    }


class SqlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, run_id: str) -> Run | None:
        row = await self._session.get(RunRow, run_id)
        return _run(row) if row else None

    async def page(self, *, limit: int, offset: int) -> list[Run]:
        rows = await self._session.scalars(
            select(RunRow).order_by(RunRow.created_at.desc(), RunRow.id.desc()).limit(limit).offset(offset)
        )
        return [_run(row) for row in rows]

    async def count(self) -> int:
        return int(await self._session.scalar(select(func.count()).select_from(RunRow)) or 0)

    async def list_active(self, limit: int) -> list[Run]:
        active = [RunStatus.QUEUED.value, RunStatus.RUNNING.value]
        rows = await self._session.scalars(
            select(RunRow).where(RunRow.status.in_(active)).order_by(RunRow.created_at.desc()).limit(limit)
        )
        return [_run(row) for row in rows]

    async def add(self, run: Run) -> None:
        self._session.add(
            RunRow(
                id=run.id,
                repo=run.repo,
                ref=run.ref,
                source_kind=run.source_kind.value,
                source_zip_key=run.source_zip_key,
                template_id=run.template_id,
                template_name=run.template_name,
                language=run.language,
                created_by=run.created_by,
                created_at=run.created_at,
                **_run_values(run),
            )
        )
        await self._session.flush()

    async def update(self, run: Run) -> None:
        await self._session.execute(update(RunRow).where(RunRow.id == run.id).values(**_run_values(run)))

    async def delete(self, run_id: str) -> None:
        await self._session.execute(delete(RegenerationRow).where(RegenerationRow.run_id == run_id))
        await self._session.execute(delete(RunRow).where(RunRow.id == run_id))


def _regeneration(row: RegenerationRow) -> Regeneration:
    return Regeneration(
        id=row.id,
        run_id=row.run_id,
        section_id=row.section_id,
        feedback=row.feedback,
        status=RunStatus(row.status),
        workflow_run_id=row.workflow_run_id,
        error=row.error,
        created_by=row.created_by,
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


class SqlRegenerationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_run(self, run_id: str) -> list[Regeneration]:
        rows = await self._session.scalars(
            select(RegenerationRow)
            .where(RegenerationRow.run_id == run_id)
            .order_by(RegenerationRow.created_at.desc())
        )
        return [_regeneration(row) for row in rows]

    async def add(self, regeneration: Regeneration) -> None:
        self._session.add(
            RegenerationRow(
                id=regeneration.id,
                run_id=regeneration.run_id,
                section_id=regeneration.section_id,
                feedback=regeneration.feedback,
                status=regeneration.status.value,
                workflow_run_id=regeneration.workflow_run_id,
                error=regeneration.error,
                created_by=regeneration.created_by,
                created_at=regeneration.created_at,
                finished_at=regeneration.finished_at,
            )
        )
        await self._session.flush()

    async def update(self, regeneration: Regeneration) -> None:
        await self._session.execute(
            update(RegenerationRow)
            .where(RegenerationRow.id == regeneration.id)
            .values(
                status=regeneration.status.value,
                error=regeneration.error,
                finished_at=regeneration.finished_at,
            )
        )


# -- agent PO ---------------------------------------------------------------------------


def _backlog(row: PoBacklogRow) -> Backlog:
    # Copies : le domaine modifie ces structures, la ligne chargée ne doit pas changer sous lui.
    return Backlog(
        id=row.id,
        title=row.title,
        document_name=row.document_name,
        document_chars=row.document_chars,
        language=row.language,
        status=BacklogStatus(row.status),
        workflow_run_id=row.workflow_run_id,
        error=row.error,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        epics=copy.deepcopy(row.epics or []),
        version=row.version,
        refine=copy.deepcopy(row.refine),
        meta=copy.deepcopy(row.meta or {}),
        jira_project_key=row.jira_project_key,
    )


def _backlog_values(backlog: Backlog) -> dict[str, object]:
    return {
        "title": backlog.title,
        "status": backlog.status.value,
        "workflow_run_id": backlog.workflow_run_id,
        "error": backlog.error,
        "updated_at": backlog.updated_at,
        "epics": copy.deepcopy(backlog.epics),
        "version": backlog.version,
        "refine": copy.deepcopy(backlog.refine),
        "meta": copy.deepcopy(backlog.meta),
        "jira_project_key": backlog.jira_project_key,
    }


class SqlBacklogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, backlog_id: str) -> Backlog | None:
        row = await self._session.get(PoBacklogRow, backlog_id, populate_existing=True)
        return _backlog(row) if row else None

    async def all(self, limit: int) -> list[Backlog]:
        rows = await self._session.scalars(
            select(PoBacklogRow)
            .order_by(PoBacklogRow.created_at.desc(), PoBacklogRow.id.desc())
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return [_backlog(row) for row in rows]

    async def add(self, backlog: Backlog) -> None:
        self._session.add(
            PoBacklogRow(
                id=backlog.id,
                document_name=backlog.document_name,
                document_chars=backlog.document_chars,
                language=backlog.language,
                created_by=backlog.created_by,
                created_at=backlog.created_at,
                **_backlog_values(backlog),
            )
        )
        await self._session.flush()

    async def update(self, backlog: Backlog, expected_version: int | None = None) -> bool:
        """Enregistre le backlog. Avec `expected_version`, seulement si personne ne l'a modifié depuis."""
        query = update(PoBacklogRow).where(PoBacklogRow.id == backlog.id)
        if expected_version is not None:
            query = query.where(PoBacklogRow.version == expected_version)
        query = query.values(**_backlog_values(backlog)).returning(PoBacklogRow.id)
        return await self._session.scalar(query) is not None

    async def delete(self, backlog_id: str) -> None:
        await self._session.execute(delete(PoBacklogRow).where(PoBacklogRow.id == backlog_id))


# -- agent QA -------------------------------------------------------------------------


def _campaign(row: QaCampaignRow) -> Campaign:
    return Campaign(
        id=row.id,
        name=row.name,
        language=row.language,
        status=RunStatus(row.status),
        workflow_run_id=row.workflow_run_id,
        error=row.error,
        created_by=row.created_by,
        created_at=row.created_at,
        finished_at=row.finished_at,
        documents=[QaDocument.from_dict(item) for item in row.documents or []],
        summary=row.summary,
        pushes=list(row.pushes or []),
    )


def _campaign_values(campaign: Campaign) -> dict[str, object]:
    return {
        "status": campaign.status.value,
        "workflow_run_id": campaign.workflow_run_id,
        "error": campaign.error,
        "finished_at": campaign.finished_at,
        "documents": [document.to_dict() for document in campaign.documents],
        "summary": campaign.summary,
        "pushes": campaign.pushes,
    }


class SqlQaCampaignRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, campaign_id: str) -> Campaign | None:
        row = await self._session.get(QaCampaignRow, campaign_id)
        return _campaign(row) if row else None

    async def page(self, *, limit: int, offset: int) -> list[Campaign]:
        rows = await self._session.scalars(
            select(QaCampaignRow)
            .order_by(QaCampaignRow.created_at.desc(), QaCampaignRow.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [_campaign(row) for row in rows]

    async def count(self) -> int:
        return int(await self._session.scalar(select(func.count()).select_from(QaCampaignRow)) or 0)

    async def list_active(self, limit: int) -> list[Campaign]:
        active = [RunStatus.QUEUED.value, RunStatus.RUNNING.value]
        rows = await self._session.scalars(
            select(QaCampaignRow)
            .where(QaCampaignRow.status.in_(active))
            .order_by(QaCampaignRow.created_at.desc())
            .limit(limit)
        )
        return [_campaign(row) for row in rows]

    async def add(self, campaign: Campaign) -> None:
        self._session.add(
            QaCampaignRow(
                id=campaign.id,
                name=campaign.name,
                language=campaign.language,
                created_by=campaign.created_by,
                created_at=campaign.created_at,
                **_campaign_values(campaign),
            )
        )
        await self._session.flush()

    async def update(self, campaign: Campaign) -> None:
        await self._session.execute(
            update(QaCampaignRow).where(QaCampaignRow.id == campaign.id).values(**_campaign_values(campaign))
        )

    async def delete(self, campaign_id: str) -> None:
        await self._session.execute(delete(QaOperationRow).where(QaOperationRow.campaign_id == campaign_id))
        await self._session.execute(delete(QaCampaignRow).where(QaCampaignRow.id == campaign_id))


def _operation(row: QaOperationRow) -> Operation:
    return Operation(
        id=row.id,
        campaign_id=row.campaign_id,
        kind=OperationKind(row.kind),
        requirement_ids=list(row.requirement_ids or []),
        instructions=row.instructions,
        status=RunStatus(row.status),
        workflow_run_id=row.workflow_run_id,
        error=row.error,
        created_by=row.created_by,
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


class SqlQaOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_campaign(self, campaign_id: str) -> list[Operation]:
        rows = await self._session.scalars(
            select(QaOperationRow)
            .where(QaOperationRow.campaign_id == campaign_id)
            .order_by(QaOperationRow.created_at.desc(), QaOperationRow.id.desc())
        )
        return [_operation(row) for row in rows]

    async def add(self, operation: Operation) -> None:
        self._session.add(
            QaOperationRow(
                id=operation.id,
                campaign_id=operation.campaign_id,
                kind=operation.kind.value,
                requirement_ids=operation.requirement_ids,
                instructions=operation.instructions,
                status=operation.status.value,
                workflow_run_id=operation.workflow_run_id,
                error=operation.error,
                created_by=operation.created_by,
                created_at=operation.created_at,
                finished_at=operation.finished_at,
            )
        )
        await self._session.flush()

    async def update(self, operation: Operation) -> None:
        await self._session.execute(
            update(QaOperationRow)
            .where(QaOperationRow.id == operation.id)
            .values(status=operation.status.value, error=operation.error, finished_at=operation.finished_at)
        )
