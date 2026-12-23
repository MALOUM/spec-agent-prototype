"""Schémas d'entrée et de sortie de l'agent QA."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from spec_api.application.qa import CampaignDetail, DocumentRef, UploadedDocument, XrayStatus
from spec_api.domain.qa import Campaign, Operation, QaDocument

from .schemas import Input


class DocumentRefIn(Input):
    key: str = Field(max_length=200)
    filename: str = Field(max_length=200)
    size: int = Field(default=0, ge=0)

    def ref(self) -> DocumentRef:
        return DocumentRef(key=self.key, filename=self.filename, size=self.size)


class CampaignCreateIn(Input):
    name: str = Field(default="", max_length=120)
    language: str = Field(default="", max_length=40)
    spec: DocumentRefIn
    context: list[DocumentRefIn] = Field(default_factory=list, max_length=12)


class RefineIn(Input):
    context: list[DocumentRefIn] = Field(default_factory=list, max_length=12)


class GenerateIn(Input):
    requirement_ids: list[str] = Field(min_length=1, max_length=20)
    instructions: str = Field(default="", max_length=4000)


class ScenarioUpdateIn(Input):
    gherkin: str | None = Field(default=None, max_length=20_000)
    included: bool | None = None


class ScenarioCreateIn(Input):
    gherkin: str = Field(max_length=20_000)


class PushIn(Input):
    project_key: str = Field(max_length=20)
    plan_summary: str = Field(max_length=250)
    requirement_ids: list[str] | None = Field(default=None, max_length=400)
    reuse_plan: bool = False
    create_execution: bool = False


class UploadedDocumentOut(BaseModel):
    key: str
    filename: str
    size: int

    @classmethod
    def of(cls, upload: UploadedDocument) -> UploadedDocumentOut:
        return cls(key=upload.key, filename=upload.filename, size=upload.size)


class DocumentOut(BaseModel):
    id: str
    filename: str
    role: str
    size: int
    added_at: datetime

    @classmethod
    def of(cls, document: QaDocument) -> DocumentOut:
        return cls(
            id=document.id,
            filename=document.filename,
            role=document.role.value,
            size=document.size,
            added_at=document.added_at,
        )


class CampaignOut(BaseModel):
    id: str
    name: str
    language: str
    status: str
    error: str
    created_by: str | None
    created_by_name: str
    created_at: datetime
    finished_at: datetime | None
    documents: list[DocumentOut]
    summary: dict[str, Any] | None
    pushes: list[dict[str, Any]]

    @classmethod
    def of(cls, campaign: Campaign, authors: dict[str, str]) -> CampaignOut:
        return cls(
            id=campaign.id,
            name=campaign.name,
            language=campaign.language,
            status=campaign.status.value,
            error=campaign.error,
            created_by=campaign.created_by,
            created_by_name=authors.get(campaign.created_by or "", ""),
            created_at=campaign.created_at,
            finished_at=campaign.finished_at,
            documents=[DocumentOut.of(document) for document in campaign.documents],
            summary=campaign.summary,
            pushes=campaign.pushes,
        )


class CampaignListOut(BaseModel):
    items: list[CampaignOut]
    total: int


class OperationOut(BaseModel):
    id: str
    kind: str
    requirement_ids: list[str]
    instructions: str
    status: str
    error: str
    created_by_name: str
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, operation: Operation, authors: dict[str, str]) -> OperationOut:
        return cls(
            id=operation.id,
            kind=operation.kind.value,
            requirement_ids=operation.requirement_ids,
            instructions=operation.instructions,
            status=operation.status.value,
            error=operation.error,
            created_by_name=authors.get(operation.created_by or "", ""),
            created_at=operation.created_at,
            finished_at=operation.finished_at,
        )


class CampaignDetailOut(CampaignOut):
    operations: list[OperationOut]
    tested_requirements: int
    scenarios: int

    @classmethod
    def of_detail(cls, detail: CampaignDetail, authors: dict[str, str]) -> CampaignDetailOut:
        return cls(
            **CampaignOut.of(detail.campaign, authors).model_dump(),
            operations=[OperationOut.of(operation, authors) for operation in detail.operations],
            tested_requirements=detail.tested_requirements,
            scenarios=detail.scenarios,
        )


class XrayStatusOut(BaseModel):
    configured: bool
    jira_url: str
    default_project: str

    @classmethod
    def of(cls, status: XrayStatus) -> XrayStatusOut:
        return cls(
            configured=status.configured, jira_url=status.jira_url, default_project=status.default_project
        )
