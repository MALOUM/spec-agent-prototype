"""Schémas d'entrée et de sortie de l'API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from spec_api.application.jira import JiraStatus
from spec_api.application.po import BacklogView, PushReport
from spec_api.application.ports import ServiceHealth, SourceExcerpt, TraceSummary
from spec_api.application.runs import ChatView, RunDetail, SectionVersion, SectionView, UploadedZip
from spec_api.domain.po import Backlog
from spec_api.domain.prompts import PromptSummary, PromptVersion
from spec_api.domain.runs import Regeneration, Run
from spec_api.domain.templates import ParsedTemplate, Template, parse_template
from spec_api.domain.users import User


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


# -- comptes --------------------------------------------------------------------


class LoginIn(Input):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


class PasswordChangeIn(Input):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class UserCreateIn(Input):
    email: str = Field(max_length=320)
    display_name: str = Field(default="", max_length=80)
    password: str = Field(max_length=256)
    role: Literal["admin", "member"] = "member"
    apps: list[str] = Field(default_factory=list, max_length=32)


class UserUpdateIn(Input):
    display_name: str | None = Field(default=None, max_length=80)
    role: Literal["admin", "member"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, max_length=256)
    apps: list[str] | None = Field(default=None, max_length=32)


class UserOut(BaseModel):
    id: str
    email: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    # Applications réellement accessibles : toutes pour un administrateur.
    apps: list[str]

    @classmethod
    def of(cls, user: User) -> UserOut:
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role.value,
            is_active=user.is_active,
            created_at=user.created_at,
            apps=list(user.accessible_apps),
        )


class SessionOut(BaseModel):
    user: UserOut
    csrf_token: str
    expires_at: datetime


# -- templates --------------------------------------------------------------------


class TemplateIn(Input):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    content: str = Field(max_length=100_000)


class TemplatePreviewIn(Input):
    content: str = Field(max_length=100_000)


class TemplateSectionOut(BaseModel):
    id: str
    title: str
    instructions: str
    static_text: str


class TemplatePreviewOut(BaseModel):
    preamble: str
    sections: list[TemplateSectionOut]

    @classmethod
    def of(cls, parsed: ParsedTemplate) -> TemplatePreviewOut:
        return cls(
            preamble=parsed.preamble,
            sections=[
                TemplateSectionOut(
                    id=s.id, title=s.title, instructions=s.instructions, static_text=s.static_text
                )
                for s in parsed.sections
            ],
        )


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    content: str
    is_default: bool
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    sections: list[TemplateSectionOut]

    @classmethod
    def of(cls, template: Template) -> TemplateOut:
        return cls(
            id=template.id,
            name=template.name,
            description=template.description,
            content=template.content,
            is_default=template.is_default,
            created_by=template.created_by,
            created_at=template.created_at,
            updated_at=template.updated_at,
            sections=TemplatePreviewOut.of(parse_template(template.content)).sections,
        )


# -- runs -------------------------------------------------------------------------


class RunCreateIn(Input):
    repo: str = Field(default="", max_length=300)
    ref: str = Field(default="", max_length=200)
    zip_key: str = Field(default="", max_length=200)
    template_id: str = Field(min_length=1, max_length=32)
    language: str = Field(default="", max_length=40)


class RegenerateIn(Input):
    feedback: str = Field(min_length=1, max_length=4000)


class PassageCommentIn(Input):
    section_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=2000)
    comment: str = Field(min_length=1, max_length=4000)
    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)


class ChatIn(Input):
    """Un message, des commentaires posés sur des passages surlignés, ou les deux."""

    message: str = Field(default="", max_length=4000)
    comments: list[PassageCommentIn] = Field(default_factory=list, max_length=10)


class PassageCommentOut(BaseModel):
    section_id: str
    quote: str
    comment: str


class ChatActionOut(BaseModel):
    name: str
    input: dict[str, Any]
    ok: bool


class ChatChangeOut(BaseModel):
    id: str
    title: str
    version: int
    how: str


class ChatMessageOut(BaseModel):
    id: str
    turn_id: str
    role: str
    text: str
    author: str
    at: str
    status: str
    error: str
    actions: list[ChatActionOut]
    changed_sections: list[ChatChangeOut]
    comments: list[PassageCommentOut]

    @classmethod
    def of(cls, item: dict[str, Any]) -> ChatMessageOut:
        def dicts(key: str) -> list[dict[str, Any]]:
            value = item.get(key)
            return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []

        return cls(
            id=str(item.get("id", "")),
            turn_id=str(item.get("turn_id", "")),
            role="assistant" if item.get("role") == "assistant" else "user",
            text=str(item.get("text", "")),
            author=str(item.get("author", "")),
            at=str(item.get("at", "")),
            comments=[
                PassageCommentOut(
                    section_id=str(c.get("section_id", "")),
                    quote=str(c.get("quote", "")),
                    comment=str(c.get("comment", "")),
                )
                for c in dicts("comments")
            ],
            status=str(item.get("status", "done")),
            error=str(item.get("error", "")),
            actions=[
                ChatActionOut(
                    name=str(a.get("name", "")),
                    input=a["input"] if isinstance(a.get("input"), dict) else {},
                    ok=bool(a.get("ok", True)),
                )
                for a in dicts("actions")
            ],
            changed_sections=[
                ChatChangeOut(
                    id=str(c.get("id", "")),
                    title=str(c.get("title", "")),
                    version=int(c.get("version", 0) or 0),
                    how=str(c.get("how", "")),
                )
                for c in dicts("changed_sections")
            ],
        )


class ChatOut(BaseModel):
    messages: list[ChatMessageOut]
    pending_turn: str

    @classmethod
    def of(cls, view: ChatView) -> ChatOut:
        return cls(messages=[ChatMessageOut.of(m) for m in view.messages], pending_turn=view.pending_turn)


class StepOut(BaseModel):
    name: str
    label: str
    state: str
    error: str
    started_at: datetime | None
    finished_at: datetime | None


class RunOut(BaseModel):
    id: str
    repo: str
    ref: str
    source_kind: str
    template_id: str | None
    template_name: str
    language: str
    status: str
    error: str
    created_by: str | None
    created_by_name: str
    created_at: datetime
    finished_at: datetime | None
    commit_sha: str
    summary: dict[str, Any] | None

    @classmethod
    def of(cls, run: Run, authors: dict[str, str]) -> RunOut:
        return cls(
            id=run.id,
            repo=run.repo,
            ref=run.ref,
            source_kind=run.source_kind.value,
            template_id=run.template_id,
            template_name=run.template_name,
            language=run.language,
            status=run.status.value,
            error=run.error,
            created_by=run.created_by,
            created_by_name=authors.get(run.created_by or "", ""),
            created_at=run.created_at,
            finished_at=run.finished_at,
            commit_sha=run.commit_sha,
            summary=run.summary,
        )


class RunListOut(BaseModel):
    items: list[RunOut]
    total: int


class RegenerationOut(BaseModel):
    id: str
    section_id: str
    feedback: str
    status: str
    error: str
    created_by_name: str
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, item: Regeneration, authors: dict[str, str]) -> RegenerationOut:
        return cls(
            id=item.id,
            section_id=item.section_id,
            feedback=item.feedback,
            status=item.status.value,
            error=item.error,
            created_by_name=authors.get(item.created_by or "", ""),
            created_at=item.created_at,
            finished_at=item.finished_at,
        )


class SectionProgressOut(BaseModel):
    id: str
    title: str
    written: bool


class RunDetailOut(BaseModel):
    run: RunOut
    steps: list[StepOut]
    sections: list[SectionProgressOut]
    context_mode: str
    file_count: int
    regenerations: list[RegenerationOut]

    @classmethod
    def of(cls, detail: RunDetail, authors: dict[str, str]) -> RunDetailOut:
        return cls(
            run=RunOut.of(detail.run, authors),
            steps=[StepOut(**step.to_dict()) for step in detail.steps],
            sections=[SectionProgressOut(id=s.id, title=s.title, written=s.written) for s in detail.sections],
            context_mode=detail.context_mode,
            file_count=detail.file_count,
            regenerations=[RegenerationOut.of(item, authors) for item in detail.regenerations],
        )


class SectionOut(BaseModel):
    id: str
    title: str
    instructions: str
    static_text: str
    markdown: str
    version: int
    feedback: str
    model: str
    generated_at: str
    tool_calls: int
    checks: dict[str, Any]
    review: dict[str, Any] | None
    usage: dict[str, Any]

    @classmethod
    def of(cls, view: SectionView) -> SectionOut:
        return cls(**view.__dict__)


class SectionVersionOut(BaseModel):
    label: str
    version: int | None
    markdown: str

    @classmethod
    def of(cls, item: SectionVersion) -> SectionVersionOut:
        return cls(label=item.label, version=item.version, markdown=item.markdown)


class SourceExcerptOut(BaseModel):
    path: str
    first_line: int
    last_line: int
    total_lines: int
    lines: list[str]
    truncated: bool

    @classmethod
    def of(cls, excerpt: SourceExcerpt) -> SourceExcerptOut:
        return cls(**excerpt.__dict__)


class UploadOut(BaseModel):
    key: str
    filename: str
    size: int
    files: int

    @classmethod
    def of(cls, upload: UploadedZip) -> UploadOut:
        return cls(**upload.__dict__)


class TraceSummaryOut(BaseModel):
    enabled: bool
    traces: int = 0
    total_cost_usd: float = 0
    url: str = ""
    trace_url: str = ""

    @classmethod
    def of(cls, summary: TraceSummary | None) -> TraceSummaryOut:
        if summary is None:
            return cls(enabled=False)
        return cls(
            enabled=True,
            traces=summary.traces,
            total_cost_usd=summary.total_cost_usd,
            url=summary.url,
            trace_url=summary.trace_url,
        )


# -- prompts ----------------------------------------------------------------------


class PromptSummaryOut(BaseModel):
    name: str
    description: str
    variables: list[str]
    latest_version: int
    labels: list[str]
    updated_at: datetime | None
    url: str

    @classmethod
    def of(cls, prompt: PromptSummary, url: str) -> PromptSummaryOut:
        return cls(**prompt.__dict__, url=url)


class PromptOut(BaseModel):
    name: str
    version: int
    text: str
    labels: list[str]
    description: str
    variables: list[str]
    commit_message: str
    versions: list[int]
    url: str

    @classmethod
    def of(cls, prompt: PromptVersion, url: str) -> PromptOut:
        return cls(**prompt.__dict__, url=url)


class PromptPublishIn(Input):
    text: str = Field(min_length=1, max_length=60_000)
    commit_message: str = Field(default="", max_length=200)


# -- système ----------------------------------------------------------------------


class ServiceHealthOut(BaseModel):
    name: str
    label: str
    ok: bool
    detail: str
    latency_ms: int
    url: str

    @classmethod
    def of(cls, health: ServiceHealth) -> ServiceHealthOut:
        return cls(**health.__dict__)


class SystemStatusOut(BaseModel):
    services: list[ServiceHealthOut]
    models: list[str]
    prompts_enabled: bool
    max_upload_mb: int


# -- Jira ---------------------------------------------------------------------------


class JiraStatusOut(BaseModel):
    configured: bool
    connected: bool
    base_url: str
    account: str
    default_project: str
    error: str

    @classmethod
    def of(cls, status: JiraStatus) -> JiraStatusOut:
        return cls(**status.__dict__)


class JiraProjectOut(BaseModel):
    key: str
    name: str


# -- agent PO -------------------------------------------------------------------------


class BacklogCreateIn(Input):
    title: str = Field(min_length=1, max_length=160)
    document_name: str = Field(default="", max_length=200)
    content: str = Field(min_length=1, max_length=1_000_000)
    language: str = Field(default="", max_length=40)


class StoryIn(Input):
    id: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=200)
    as_a: str = Field(default="", max_length=200)
    i_want: str = Field(default="", max_length=600)
    so_that: str = Field(default="", max_length=600)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=20)
    priority: Literal["high", "medium", "low"] = "medium"
    points: int | None = None
    source: str = Field(default="", max_length=200)


class EpicIn(Input):
    id: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    scope: str = Field(default="", max_length=600)
    stories: list[StoryIn] = Field(default_factory=list, max_length=60)


class BacklogSaveIn(Input):
    title: str = Field(min_length=1, max_length=160)
    epics: list[EpicIn] = Field(max_length=40)
    # Version lue par l'écran : l'enregistrement est refusé si le backlog a changé depuis.
    version: int = Field(ge=1)


class BacklogRefineIn(Input):
    scope: Literal["story", "epic", "new_epic"]
    epic_id: str = Field(default="", max_length=40)
    story_id: str = Field(default="", max_length=40)
    instruction: str = Field(min_length=1, max_length=2000)


class BacklogPushIn(Input):
    project_key: str = Field(min_length=2, max_length=20)
    # Vide : tout le backlog. Sinon cet epic et ses stories.
    epic_id: str = Field(default="", max_length=40)


class JiraLinkOut(BaseModel):
    key: str
    url: str
    pushed_at: str = ""


class StoryOut(BaseModel):
    id: str
    title: str
    as_a: str
    i_want: str
    so_that: str
    acceptance_criteria: list[str]
    priority: str
    points: int | None
    source: str
    jira: JiraLinkOut | None


class EpicOut(BaseModel):
    id: str
    title: str
    description: str
    scope: str
    stories: list[StoryOut]
    jira: JiraLinkOut | None


class BacklogRefineOut(BaseModel):
    status: str
    scope: str = ""
    epic_id: str = ""
    story_id: str = ""
    instruction: str = ""
    error: str = ""
    changed: list[str] = Field(default_factory=list)


class BacklogSummaryOut(BaseModel):
    id: str
    title: str
    document_name: str
    document_chars: int
    language: str
    status: str
    error: str
    created_by_name: str
    created_at: datetime
    updated_at: datetime
    epic_count: int
    story_count: int
    pushed_count: int
    jira_project_key: str

    @classmethod
    def of(cls, backlog: Backlog, authors: dict[str, str]) -> BacklogSummaryOut:
        return cls(**_backlog_summary(backlog, authors))


def _backlog_summary(backlog: Backlog, authors: dict[str, str]) -> dict[str, Any]:
    return {
        "id": backlog.id,
        "title": backlog.title,
        "document_name": backlog.document_name,
        "document_chars": backlog.document_chars,
        "language": backlog.language,
        "status": backlog.status.value,
        "error": backlog.error,
        "created_by_name": authors.get(backlog.created_by or "", ""),
        "created_at": backlog.created_at,
        "updated_at": backlog.updated_at,
        "epic_count": len(backlog.epics),
        "story_count": backlog.story_count,
        "pushed_count": backlog.pushed_count,
        "jira_project_key": backlog.jira_project_key,
    }


class BacklogProgressOut(BaseModel):
    phase: str
    done: int
    total: int


class BacklogOut(BacklogSummaryOut):
    version: int
    epics: list[EpicOut]
    refine: BacklogRefineOut | None
    progress: BacklogProgressOut
    model: str
    document_truncated: bool

    @classmethod
    def of_view(cls, view: BacklogView, authors: dict[str, str]) -> BacklogOut:
        backlog = view.backlog
        return cls(
            **_backlog_summary(backlog, authors),
            version=backlog.version,
            epics=[EpicOut.model_validate(epic) for epic in backlog.epics],
            refine=BacklogRefineOut.model_validate(backlog.refine) if backlog.refine else None,
            progress=BacklogProgressOut(**view.progress.__dict__),
            model=str(backlog.meta.get("model") or ""),
            document_truncated=bool(backlog.meta.get("document_truncated")),
        )


class PushErrorOut(BaseModel):
    id: str
    title: str
    message: str


class BacklogPushOut(BaseModel):
    backlog: BacklogOut
    created: int
    updated: int
    unchanged: int
    errors: list[PushErrorOut]

    @classmethod
    def of(cls, backlog: Backlog, report: PushReport, authors: dict[str, str]) -> BacklogPushOut:
        return cls(
            backlog=BacklogOut.of_view(BacklogView(backlog=backlog), authors),
            created=report.created,
            updated=report.updated,
            unchanged=report.unchanged,
            errors=[PushErrorOut(**error.__dict__) for error in report.errors],
        )
